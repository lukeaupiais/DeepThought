"""The fields a Django REST framework serializer writes and reads
(https://www.django-rest-framework.org/api-guide/serializers/).

A serializer is a class deriving, directly or through repository
classes, from a class of ``rest_framework.serializers``. Its fields are
the class attributes set to a field instance: a call of a class of
``rest_framework`` (``serializers.CharField()``, ``PrimaryKeyRelatedField``)
or of another serializer (a nested one). A ``ModelSerializer`` also takes
the fields its ``Meta`` class names from ``Meta.model``
(https://www.django-rest-framework.org/api-guide/serializers/#modelserializer):
each name of ``Meta.fields`` (string literals, lists joined with ``+``,
another serializer's ``Base.Meta.fields``) that is no declared field is
the model's class attribute of that name (on the model or a repository
base of it);
``"__all__"`` takes every model attribute set to a call of
``django.db.models`` (a model field), less ``Meta.exclude``. Each field
travels under its attribute name. A ``write_only`` field is not written
and a ``read_only`` one is not read, given on the field or in
``Meta.read_only_fields`` / ``Meta.extra_kwargs``.

Library classes are told by the module the file imports them from, as
DRF and Django document them; repository classes through the index.
"""

from deepthought.analysis.tools.service_contracts.contributions import WireNames

_DEPTH = 8
_SERIALIZERS = "rest_framework.serializers"
_FIELDS = "rest_framework"
_MODEL_FIELDS = "django.db.models"


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode(errors="replace")


def _class(tree, line):
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "class_definition":
            name = node.child_by_field_name("name")
            if name is not None and name.start_point.row + 1 == line:
                return node
        stack.extend(reversed(node.named_children))
    return None


def _imports(root, content):
    """{local name: module or module.name it binds} of a module's imports."""
    bound = {}
    for statement in root.named_children:
        if statement.type == "import_from_statement":
            module = statement.child_by_field_name("module_name")
            if module is None:
                continue
            origin = _text(module, content)
            for item in statement.children_by_field_name("name"):
                name = (
                    item.child_by_field_name("name")
                    if item.type == "aliased_import"
                    else item
                )
                alias = (
                    item.child_by_field_name("alias")
                    if item.type == "aliased_import"
                    else item
                )
                bound[_text(alias, content)] = f"{origin}.{_text(name, content)}"
        elif statement.type == "import_statement":
            for item in statement.named_children:
                if item.type == "aliased_import":
                    bound[_text(item.child_by_field_name("alias"), content)] = _text(
                        item.child_by_field_name("name"), content
                    )
                elif item.type == "dotted_name":
                    written = _text(item, content)
                    bound[written.split(".")[0]] = written.split(".")[0]
    return bound


def _qualified(node, content, imports):
    """The dotted name an imported name or attribute chain stands for."""
    if node is None:
        return None
    if node.type == "identifier":
        return imports.get(_text(node, content))
    if node.type == "attribute":
        owner = _qualified(node.child_by_field_name("object"), content, imports)
        attribute = node.child_by_field_name("attribute")
        return None if owner is None else f"{owner}.{_text(attribute, content)}"
    return None


def _within(qualified, module):
    return qualified is not None and (
        qualified == module or qualified.startswith(module + ".")
    )


def _base_name(base):
    while base is not None and base.type == "subscript":
        base = base.child_by_field_name("value")
    return (
        base if base is not None and base.type in ("identifier", "attribute") else None
    )


def _last_name(node):
    if node is not None and node.type == "attribute":
        return node.child_by_field_name("attribute")
    return node


class _Place:
    def __init__(self, file, tree, content, line, resolve):
        self.file, self.tree, self.content = file, tree, content
        self.line, self.resolve = line, resolve
        self.node = _class(tree, line)
        self.imports = _imports(tree.root_node, content)

    def body(self):
        body = None if self.node is None else self.node.child_by_field_name("body")
        return [] if body is None else body.named_children

    def assignments(self):
        """(name node, value node) of the class body's ``name = value``."""
        for statement in self.body():
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            left = assignment.child_by_field_name("left")
            if (
                assignment.type == "assignment"
                and left is not None
                and left.type == "identifier"
            ):
                yield left, assignment.child_by_field_name("right")

    def classes(self, node):
        """The repository classes a name of this file stands for."""
        last = _last_name(node)
        if last is None or last.type != "identifier":
            return []
        return [
            p
            for file, tree, content, line, resolve in self.resolve(last)
            if (p := _Place(file, tree, content, line, resolve)).node is not None
        ]

    def bases(self):
        superclasses = (
            None if self.node is None else self.node.child_by_field_name("superclasses")
        )
        return [
            b
            for b in ([] if superclasses is None else superclasses.named_children)
            if _base_name(b) is not None
        ]


def _is_serializer(place, depth=0):
    for base in place.bases():
        written = _base_name(base)
        if _within(_qualified(written, place.content, place.imports), _SERIALIZERS):
            return True
        if depth < _DEPTH and any(
            _is_serializer(p, depth + 1) for p in place.classes(written)
        ):
            return True
    return False


def _keywords(call, content):
    arguments = call.child_by_field_name("arguments")
    return {
        _text(a.child_by_field_name("name"), content): a.child_by_field_name("value")
        for a in ([] if arguments is None else arguments.named_children)
        if a.type == "keyword_argument"
    }


def _strings(node, content):
    """The string literals of a list or tuple, or None."""
    if node is None or node.type not in ("list", "tuple"):
        return None
    found = []
    for item in node.named_children:
        if item.type != "string" or any(
            c.type == "interpolation" for c in item.named_children
        ):
            return None
        found.append(
            "".join(
                _text(c, content)
                for c in item.named_children
                if c.type == "string_content"
            )
        )
    return found


def _string(node, content):
    """The text of a string literal, or None."""
    if node is None or node.type != "string":
        return None
    return "".join(
        _text(c, content) for c in node.named_children if c.type == "string_content"
    )


def _declared(place):
    """{name: (line, write_only, read_only)} of the serializer's own
    declared fields."""
    found = {}
    for name, value in place.assignments():
        if value is None or value.type != "call":
            continue
        function = value.child_by_field_name("function")
        qualified = _qualified(function, place.content, place.imports)
        if not _within(qualified, _FIELDS) and not any(
            _is_serializer(p) for p in place.classes(function)
        ):
            continue
        keywords = _keywords(value, place.content)
        found[_text(name, place.content)] = (
            name.start_point.row + 1,
            "write_only" in keywords and keywords["write_only"].type == "true",
            "read_only" in keywords and keywords["read_only"].type == "true",
        )
    return found


def _names(place, value, depth=0):
    """The strings a ``Meta`` option's value lists: a list or tuple of
    string literals, lists joined with ``+``, or the same option of a
    repository serializer's ``Meta`` (``Base.Meta.fields + ["x"]``).
    None when any part is something else."""
    if value is None:
        return None
    if value.type == "parenthesized_expression" and value.named_children:
        return _names(place, value.named_children[0], depth)
    if value.type == "binary_operator":
        operator = value.child_by_field_name("operator")
        left = _names(place, value.child_by_field_name("left"), depth)
        right = _names(place, value.child_by_field_name("right"), depth)
        if operator is None or operator.type != "+" or left is None or right is None:
            return None
        return left + right
    if value.type == "attribute" and depth < _DEPTH:
        meta = value.child_by_field_name("object")
        key = value.child_by_field_name("attribute")
        owner = None if meta is None else meta.child_by_field_name("object")
        if (
            meta is None
            or meta.type != "attribute"
            or _text(meta.child_by_field_name("attribute"), place.content) != "Meta"
            or owner is None
            or owner.type != "identifier"
        ):
            return None
        found = [
            _names(other, option, depth + 1)
            for other in place.classes(owner)
            for option in [_meta_option(other, _text(key, place.content))]
        ]
        return found[0] if len(found) == 1 else None
    return _strings(value, place.content)


def _meta_option(place, key):
    """The value node of ``key = ...`` in the class's ``Meta``, or None."""
    meta = _meta(place)
    body = None if meta is None else meta.child_by_field_name("body")
    for statement in [] if body is None else body.named_children:
        if statement.type != "expression_statement" or not statement.named_children:
            continue
        assignment = statement.named_children[0]
        left = assignment.child_by_field_name("left")
        if (
            assignment.type == "assignment"
            and left is not None
            and _text(left, place.content) == key
        ):
            return assignment.child_by_field_name("right")
    return None


def _meta(place):
    for statement in place.body():
        if statement.type == "class_definition":
            name = statement.child_by_field_name("name")
            if _text(name, place.content) == "Meta":
                return statement
    return None


def _model_fields(model, depth=0):
    """{name: (file, line, is a model field)} of a model's class
    attributes, its repository bases' included (nearer classes win)."""
    found = {}
    if depth < _DEPTH:
        for base in model.bases():
            for parent in model.classes(_base_name(base)):
                found.update(_model_fields(parent, depth + 1))
    for name, value in model.assignments():
        field = (
            value is not None
            and value.type == "call"
            and _within(
                _qualified(
                    value.child_by_field_name("function"), model.content, model.imports
                ),
                _MODEL_FIELDS,
            )
        )
        found[_text(name, model.content)] = (
            model.file,
            name.start_point.row + 1,
            field,
        )
    return found


def declare(tree, content, line, sending, resolve):
    """[(member, line, name, file)] of the fields a serializer class
    declares and takes from its Meta.model; [] for another class."""
    place = _Place(None, tree, content, line, resolve)
    if place.node is None or not _is_serializer(place):
        return []
    declared = _declared(place)
    meta = _meta(place)
    listed, exclude, read_only, extra = None, [], set(), {}
    model = []
    if meta is not None:
        body = meta.child_by_field_name("body")
        for statement in [] if body is None else body.named_children:
            if statement.type != "expression_statement" or not statement.named_children:
                continue
            assignment = statement.named_children[0]
            left = assignment.child_by_field_name("left")
            value = assignment.child_by_field_name("right")
            if assignment.type != "assignment" or left is None or value is None:
                continue
            key = _text(left, content)
            if key == "model":
                model = place.classes(value)
            elif key == "fields":
                listed = (
                    "__all__"
                    if value.type == "string" and _string(value, content) == "__all__"
                    else _names(place, value)
                )
            elif key == "exclude":
                exclude = _names(place, value) or []
            elif key == "read_only_fields":
                read_only = set(_names(place, value) or ())
            elif key == "extra_kwargs" and value.type == "dictionary":
                for pair in value.named_children:
                    name = pair.child_by_field_name("key")
                    options = pair.child_by_field_name("value")
                    if pair.type != "pair" or name is None or name.type != "string":
                        continue
                    if options is not None and options.type == "dictionary":
                        flags = {}
                        for option in options.named_children:
                            k = option.child_by_field_name("key")
                            v = option.child_by_field_name("value")
                            if (
                                option.type == "pair"
                                and k is not None
                                and k.type == "string"
                            ):
                                flags[_string(k, content)] = (
                                    v is not None and v.type == "true"
                                )
                        extra[_string(name, content)] = flags
    found = []

    def add(name, at, file, write_only, read_only_field):
        flags = extra.get(name, {})
        write_only = write_only or flags.get("write_only", False)
        read_only_field = (
            read_only_field or name in read_only or flags.get("read_only", False)
        )
        if (sending and write_only) or (not sending and read_only_field):
            return
        found.append((name, at, name, file))

    for name, (at, write_only, read_only_field) in declared.items():
        if listed in (None, "__all__") or name in listed:
            add(name, at, None, write_only, read_only_field)
    if listed is None and exclude:
        listed = "__all__"
    if len(model) == 1 and listed is not None:
        attributes = _model_fields(model[0])
        if listed == "__all__":
            names = [
                n
                for n, (_, _, field) in attributes.items()
                if field and n not in exclude
            ]
        else:
            names = listed
        for name in names:
            if name in declared or name not in attributes:
                continue
            file, at, _ = attributes[name]
            add(name, at, file, False, False)
    return found


WIRE_NAMES = WireNames(declare=declare)
