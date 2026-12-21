"""Python names that another module of the repository defines, folded to
the value that module gives them.

A name (``TOPIC`` after ``from app.config import TOPIC``) or a module
attribute (``config.TOPIC`` after ``from app import config``) is followed to
its definition as the scip-python index resolves the reference. When that
is a name another analyzed module binds exactly once at its top level by an
assignment, the name folds to the value of that assignment, as ``folding``
folds it in that module: literals, joins, its own constants and, under an
environment reader (``environment_reads.EnvironmentValues``), its
environment reads, resolved where the importing file runs. A call of a
module-level function (of any analyzed module, its own included) whose body
is one ``return`` folds to the returned expression, with the call's
positional arguments, folded where it is made, in place of its parameters.
A member of a
string enum (a class deriving from ``enum.StrEnum``, or from ``str`` and an
``enum`` class) folds to its string, and so does a class attribute read
through a class with no base but ``object`` (``Names.SEND``) that the
class body binds once to
a fixed text and nothing in the class assigns again. Anything else (an
attribute read through an instance, a function, a name bound twice, a file
no index covers) is left to the importing file's own folding.
"""

import re

from ..environment.environment_reads import EnvRead, EnvironmentValues
from .folding import Folder, _python_returned, text
from ..routes.http import PLACEHOLDER

_MAX_DEPTH = 8


class ModuleConstants:
    def __init__(self, indexed, sources):
        """``indexed`` is the run's ``ScipReferences``; ``sources``
        {file: (tree, content)} are the analyzed Python files."""
        self.indexed = indexed
        self.sources = sources
        self.file_of = {id(content): file for file, (_, content) in sources.items()}

    def value(self, node, folder, depth):
        """The value of ``node`` in ``folder``'s file when it names another
        module's top-level constant, else None."""
        if node.type == "call":
            return self._returned(node, folder, depth)
        if node.type == "attribute":
            found = self._enum_value(node, folder, depth)
            if found is not None:
                return found
        if node.type == "identifier":
            if folder.binding(node) is not None:
                return None
            target = node
        elif node.type == "attribute":
            owner = node.child_by_field_name("object")
            if owner.type == "identifier" and text(owner, folder.content) in (
                "self",
                "cls",
            ):
                return None
            target = node.child_by_field_name("attribute")
        else:
            return None
        file = self.file_of.get(id(folder.content))
        if file is None or target is None:
            return None
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined == file or defined not in self.sources:
            return None
        if depth >= _MAX_DEPTH:
            return PLACEHOLDER
        tree, content = self.sources[defined]
        root = tree.root_node
        name = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        if name is None or name.type != "identifier":
            return None
        assignment = name.parent
        if (
            assignment is None
            or assignment.type != "assignment"
            or assignment.child_by_field_name("left") != name
            or assignment.parent is None
            or assignment.parent.type != "expression_statement"
        ):
            return None
        module = Folder("python", root, content)
        if folder.environment is not None:
            module.environment = EnvironmentValues(
                "python",
                root,
                content,
                folder.environment.resolve,
                defined,
                getattr(folder.environment, "aliases", None),
            )
        if assignment.parent.parent != root:
            cls = self._class_of(defined, assignment)
            if cls is not None and self._string_enum(defined, cls):
                # A member of a string enum is its string: Enum members
                # cannot be rebound, and a str mixin makes the member that
                # text wherever it is passed.
                value = module.evaluate(
                    assignment.child_by_field_name("right"), depth + 1
                )
                return value if isinstance(value, str) else None
            setting = self._setting(defined, name, assignment, module, folder, depth)
            if setting is not None or cls is None or node.type != "attribute":
                return setting
            return self._class_constant(
                file, node, defined, cls, name, assignment, module, depth
            )
        bound = module.binding(name)
        if bound is None or bound[1] is None:
            return None
        return module.evaluate(bound[1], depth + 1)

    def _returned(self, node, folder, depth):
        """The value a call of a module-level function returns when the
        function's last statement is its only ``return``, else None."""
        callee = node.child_by_field_name("function")
        if callee is None:
            return None
        target = (
            callee.child_by_field_name("attribute")
            if callee.type == "attribute"
            else callee if callee.type == "identifier" else None
        )
        file = self.file_of.get(id(folder.content))
        if file is None or target is None:
            return None
        arguments = node.child_by_field_name("arguments")
        passed = [
            c
            for c in (arguments.named_children if arguments is not None else ())
            if c.type != "comment"
        ]
        if any(
            c.type in ("keyword_argument", "list_splat", "dictionary_splat")
            for c in passed
        ):
            return None
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined not in self.sources:
            return None
        tree, content = self.sources[defined]
        root = tree.root_node
        name = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        function = name.parent if name is not None else None
        if (
            function is None
            or function.type != "function_definition"
            or function.child_by_field_name("name") != name
            or function.parent != root
        ):
            return None
        # What the body returns on every path: its last statement, the only
        # return; statements before it (a guard raising on a bad argument,
        # logging) return nothing.
        returned = _python_returned(function.child_by_field_name("body"))
        if returned is None:
            return None
        values = [returned]
        if depth >= _MAX_DEPTH:
            return PLACEHOLDER
        module = Folder("python", root, content)
        module.modules = self
        if folder.environment is not None:
            module.environment = EnvironmentValues(
                "python", root, content, folder.environment.resolve
            )
        if passed:
            module = module.with_arguments(
                function,
                {i: folder.evaluate(a, depth + 1) for i, a in enumerate(passed)},
            )
            module.modules = self
        return module.evaluate(values[0], depth + 1)

    def _class_constant(
        self, file, node, defined, cls, name, assignment, module, depth
    ):
        """The text of a class attribute read through the class itself
        (``Names.SEND``, the index resolving ``Names`` to the class) of a
        class with no base but ``object``: the class body binds it once and nothing in the class assigns it again
        (``cls.SEND = ...``). Only a fixed text counts."""
        owner = node.child_by_field_name("object")
        if owner is not None and owner.type == "attribute":
            owner = owner.child_by_field_name("attribute")
        if owner is None or owner.type != "identifier":
            return None
        symbols = self.indexed.symbols(
            file, owner.start_point.row + 1, owner.start_point.column
        )
        if not symbols or not all(s.endswith("#") for s in symbols):
            return None
        bases = cls.child_by_field_name("superclasses")
        for base in bases.named_children if bases is not None else ():
            # A plain namespace class only: an Enum member (or any class a
            # base can give a metaclass) is not its assigned value.
            at = (
                base.child_by_field_name("attribute")
                if base.type == "attribute"
                else base
            )
            found = (
                self.indexed.symbols(
                    defined, at.start_point.row + 1, at.start_point.column
                )
                if at is not None
                else None
            )
            if not found or not all(_OBJECT.search(s) for s in found):
                return None
        content = self.sources[defined][1]
        spelled = text(name, content)
        bound = 0
        stack = [cls.child_by_field_name("body")]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            if current.type in ("assignment", "augmented_assignment"):
                left = current.child_by_field_name("left")
                if left is not None and left.type == "identifier":
                    # Only the class body's own statements bind the class
                    # attribute; a method's local of that name does not.
                    if text(left, content) == spelled and current.parent.parent == (
                        cls.child_by_field_name("body")
                    ):
                        bound += 1
                elif left is not None and left.type == "attribute":
                    attribute = left.child_by_field_name("attribute")
                    if text(attribute, content) == spelled:
                        return None
            stack.extend(current.named_children)
        if bound != 1:
            return None
        value = module.evaluate(assignment.child_by_field_name("right"), depth + 1)
        if not isinstance(value, str) or PLACEHOLDER in value:
            return None
        return value

    # -- pydantic settings ----------------------------------------------------

    def _enum_value(self, node, folder, depth):
        """``Kind.MEMBER.value``: the value the enum class's body gives the
        member, when the index resolves ``MEMBER`` to a name a top-level
        class deriving from the standard library's ``enum`` classes binds
        once in its body (members cannot be rebound). None otherwise."""
        member = node.child_by_field_name("object")
        if (
            text(node.child_by_field_name("attribute"), folder.content) != "value"
            or member is None
            or member.type != "attribute"
        ):
            return None
        file = self.file_of.get(id(folder.content))
        at = member.child_by_field_name("attribute")
        if file is None or at is None:
            return None
        sites = self.indexed.definition_sites(
            file, at.start_point.row + 1, at.start_point.column
        )
        if not sites or len(sites) != 1 or sites[0][0] not in self.sources:
            return None
        defined, line, column = sites[0]
        if depth >= _MAX_DEPTH:
            return PLACEHOLDER
        tree, content = self.sources[defined]
        name = tree.root_node.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        assignment = name.parent if name is not None else None
        if (
            assignment is None
            or assignment.type != "assignment"
            or assignment.child_by_field_name("left") != name
            or assignment.child_by_field_name("right") is None
        ):
            return None
        cls = self._class_of(defined, assignment)
        if cls is None or not self._enum(defined, cls):
            return None
        module = Folder("python", tree.root_node, content)
        module.modules = self
        value = module.evaluate(assignment.child_by_field_name("right"), depth + 1)
        return value if isinstance(value, str) else None

    def _enum(self, file, cls):
        """Whether ``cls`` derives from one of the standard library's
        ``enum`` classes, as the index names its bases."""
        bases = cls.child_by_field_name("superclasses")
        for base in bases.named_children if bases is not None else ():
            if base.type not in ("identifier", "attribute"):
                continue
            at = (
                base.child_by_field_name("attribute")
                if base.type == "attribute"
                else base
            )
            for symbol in (
                self.indexed.symbols(
                    file, at.start_point.row + 1, at.start_point.column
                )
                or ()
            ):
                if _ANY_ENUM.search(symbol):
                    return True
        return False

    def _class_of(self, file, assignment):
        """The top-level class whose body holds ``assignment``, or None."""
        statement = assignment.parent
        body = statement.parent if statement is not None else None
        cls = body.parent if body is not None else None
        if (
            body is None
            or body.type != "block"
            or cls is None
            or cls.type != "class_definition"
            or cls.parent is None
            or cls.parent != self.sources[file][0].root_node
        ):
            return None
        return cls

    def _settings_class(self, file, cls, depth=0):
        """Whether ``cls`` (in ``file``) is a pydantic BaseSettings subclass,
        as the index names its bases, through the repository's own classes;
        and the (env_prefix, case_sensitive) it and its bases configure."""
        if depth > _MAX_DEPTH:
            return None
        content = self.sources[file][1]
        config = _settings_config(cls, content)
        bases = cls.child_by_field_name("superclasses")
        for base in bases.named_children if bases is not None else ():
            if base.type not in ("identifier", "attribute"):
                continue
            at = (
                base.child_by_field_name("attribute")
                if base.type == "attribute"
                else base
            )
            line, column = at.start_point.row + 1, at.start_point.column
            if any(
                _BASE_SETTINGS.search(s)
                for s in self.indexed.symbols(file, line, column) or ()
            ):
                return {**_DEFAULT_CONFIG, **config}
            for defined, d_line, d_column in (
                self.indexed.definition_sites(file, line, column) or ()
            ):
                if defined not in self.sources:
                    continue
                tree = self.sources[defined][0]
                node = tree.root_node.descendant_for_point_range(
                    (d_line - 1, d_column), (d_line - 1, d_column)
                )
                parent = node.parent if node is not None else None
                if parent is None or parent.type != "class_definition":
                    continue
                inherited = self._settings_class(defined, parent, depth + 1)
                if inherited is not None:
                    return {**inherited, **config}
        return None

    def _string_enum(self, file, cls):
        """Whether ``cls`` derives from the standard library's ``StrEnum``,
        or from ``str`` and an ``enum`` class, as the index names its
        bases."""
        bases = cls.child_by_field_name("superclasses")
        symbols = []
        for base in bases.named_children if bases is not None else ():
            if base.type not in ("identifier", "attribute"):
                continue
            at = (
                base.child_by_field_name("attribute")
                if base.type == "attribute"
                else base
            )
            symbols.extend(
                self.indexed.symbols(
                    file, at.start_point.row + 1, at.start_point.column
                )
                or ()
            )
        if any(_STR_ENUM.search(s) for s in symbols):
            return True
        return any(_STR.search(s) for s in symbols) and any(
            _ENUM.search(s) for s in symbols
        )

    def _setting(self, file, name, assignment, module, folder, depth):
        """A field of a pydantic settings class: the environment variable
        named by the class's env_prefix and the field's name (or its alias),
        else the field's default."""
        cls = self._class_of(file, assignment)
        if cls is None or folder.environment is None:
            return None
        config = self._settings_class(file, cls)
        if config is None:
            return None
        field = _field(config, name, assignment, module, depth, self.sources[file][1])
        if field is None:
            return None
        variable, default = field
        if variable == PLACEHOLDER:
            return PLACEHOLDER
        fallback = None
        if default is not None and default.type not in ("none", "ellipsis"):
            fallback = module.evaluate(default, depth + 1)
        return folder.environment.resolve(
            variable, fallback, case_sensitive=config["case_sensitive"]
        )

    def settings_reads(self, spelling):
        """EnvReads of the fields of the repository's settings classes: each
        reads the variable its prefix and name (or alias) give, at the
        field's name. A class that matches names without case reads the
        variable as ``spelling(file, name)`` spells it."""
        reads = []
        for file, (tree, content) in sorted(self.sources.items()):
            for cls in tree.root_node.named_children:
                if cls.type == "decorated_definition":
                    cls = cls.child_by_field_name("definition")
                if cls is None or cls.type != "class_definition":
                    continue
                config = self._settings_class(file, cls)
                if config is None:
                    continue
                module = Folder("python", tree.root_node, content)
                body = cls.child_by_field_name("body")
                for statement in body.named_children if body is not None else ():
                    assignment = (
                        statement.named_children[0]
                        if statement.type == "expression_statement"
                        and statement.named_children
                        else None
                    )
                    if assignment is None or assignment.type != "assignment":
                        continue
                    name = assignment.child_by_field_name("left")
                    annotation = assignment.child_by_field_name("type")
                    if (
                        name is None
                        or name.type != "identifier"
                        or annotation is None
                        or text(name, content).startswith("_")
                        or text(name, content) == "model_config"
                        or "ClassVar" in text(annotation, content)
                    ):
                        continue
                    field = _field(config, name, assignment, module, 0, content)
                    if field is None or field[0] == PLACEHOLDER or not field[0]:
                        continue
                    variable = field[0]
                    if not config["case_sensitive"]:
                        variable = spelling(file, variable)
                    reads.append(
                        EnvRead(
                            file,
                            name.start_point.row + 1,
                            name.start_point.column,
                            variable,
                            "pydantic-settings",
                        )
                    )
        return reads


def _field(config, name, assignment, module, depth, content):
    """(variable, default node) of a settings field: the prefix and the
    field's name, or its Field alias as written (PLACEHOLDER when the alias
    is not literal); None when its value is a call other than Field."""
    variable = config["env_prefix"] + text(name, content)
    default = assignment.child_by_field_name("right")
    if default is not None and default.type == "call":
        function = default.child_by_field_name("function")
        if text(function, content).rpartition(".")[2] != "Field":
            return None
        keywords, positional = {}, []
        for argument in default.child_by_field_name("arguments").named_children:
            if argument.type == "keyword_argument":
                keywords[text(argument.child_by_field_name("name"), content)] = (
                    argument.child_by_field_name("value")
                )
            elif argument.type != "comment":
                positional.append(argument)
        for key in ("validation_alias", "alias", "env"):
            if key in keywords:
                alias = module.evaluate(keywords[key], depth + 1)
                variable = PLACEHOLDER if PLACEHOLDER in alias else alias
                break
        default = positional[0] if positional else keywords.get("default")
    return variable, default


# pydantic-settings (v2) and pydantic v1's BaseSettings, as scip-python
# names them.
_BASE_SETTINGS = re.compile(r"`pydantic(?:_settings)?(?:\.[\w.]+)?`/BaseSettings#")
_DEFAULT_CONFIG = {"env_prefix": "", "case_sensitive": False}
_STR_ENUM = re.compile(r" python-stdlib \S+ enum/StrEnum#$")
_ENUM = re.compile(r" python-stdlib \S+ enum/(?:Enum|ReprEnum)#$")
_ANY_ENUM = re.compile(
    r" python-stdlib \S+ enum/(?:Enum|ReprEnum|StrEnum|IntEnum|Flag|IntFlag)#$"
)
_STR = re.compile(r" python-stdlib \S+ builtins/str#$")
_OBJECT = re.compile(r" python-stdlib \S+ builtins/object#$")


def _settings_config(cls, content):
    """{env_prefix, case_sensitive} a settings class's body sets: v2's
    ``model_config = SettingsConfigDict(...)`` (or a dict literal) and v1's
    nested ``class Config``, when written as literals."""
    found = {}
    body = cls.child_by_field_name("body")
    for statement in body.named_children if body is not None else ():
        if (
            statement.type == "class_definition"
            and text(statement.child_by_field_name("name"), content) == "Config"
        ):
            inner = statement.child_by_field_name("body")
            for item in inner.named_children if inner is not None else ():
                assignment = item.named_children[0] if item.named_children else None
                if assignment is None or assignment.type != "assignment":
                    continue
                key = text(assignment.child_by_field_name("left"), content)
                _setting_option(
                    found, key, assignment.child_by_field_name("right"), content
                )
            continue
        assignment = statement.named_children[0] if statement.named_children else None
        if (
            statement.type != "expression_statement"
            or assignment is None
            or assignment.type != "assignment"
            or text(assignment.child_by_field_name("left"), content) != "model_config"
        ):
            continue
        value = assignment.child_by_field_name("right")
        if value is None:
            continue
        if value.type == "call":
            for argument in value.child_by_field_name("arguments").named_children:
                if argument.type == "keyword_argument":
                    _setting_option(
                        found,
                        text(argument.child_by_field_name("name"), content),
                        argument.child_by_field_name("value"),
                        content,
                    )
        elif value.type == "dictionary":
            for pair in value.named_children:
                if pair.type == "pair":
                    key = pair.child_by_field_name("key")
                    if key.type == "string":
                        _setting_option(
                            found,
                            text(key, content).strip("\"'"),
                            pair.child_by_field_name("value"),
                            content,
                        )
    return found


def _setting_option(found, key, value, content):
    if value is None:
        return
    if key == "env_prefix" and value.type == "string":
        found[key] = text(value, content)[1:-1]
    elif key == "case_sensitive" and value.type in ("true", "false"):
        found[key] = value.type == "true"


def variables_of(file, node, indexed, reads, sources, depth=0):
    """The environment variables the Python expression ``node`` of ``file``
    is built from: the reads (``environment_reads.EnvRead``, by file in
    ``reads``) inside it, and those of what its names stand for: a value
    the file binds them to once (``folding.Folder.binding``), and, where the
    scip-python index resolves a name to another analyzed module, that
    module's single assignment of it or the settings field it reads."""
    if depth > _MAX_DEPTH or file not in sources:
        return set()
    tree, content = sources[file]
    start, end = node.start_point, node.end_point
    found = {
        r.name
        for r in reads.get(file, ())
        if not r.sets and start <= (r.line - 1, r.column) < end
    }
    folder = Folder("python", tree.root_node, content)
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "call":
            # A call's arguments, not what the function returns.
            arguments = current.child_by_field_name("arguments")
            stack.extend(arguments.named_children if arguments is not None else ())
            continue
        if current.type == "keyword_argument":
            value = current.child_by_field_name("value")
            stack.extend([value] if value is not None else [])
            continue
        if current.type == "conditional_expression":
            # ``a if test else b``: the values, not the test.
            values = [c for c in current.named_children if c.type != "comment"]
            stack.extend(values[:1] + values[2:3])
            continue
        if current.type == "attribute":
            target = current.child_by_field_name("attribute")
        elif current.type == "identifier":
            target = current
        else:
            stack.extend(current.named_children)
            continue
        if current.type == "identifier":
            bound = folder.binding(current)
            if bound is not None:
                found |= variables_of(
                    file, bound[1], indexed, reads, sources, depth + 1
                )
                continue
        sites = indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            if current.type == "attribute":
                stack.append(current.child_by_field_name("object"))
            continue
        defined, line, column = sites[0]
        at = {
            r.name
            for r in reads.get(defined, ())
            if not r.sets and (r.line, r.column) == (line, column)
        }
        if at:
            found |= at
            continue
        if defined not in sources or (defined, line, column) == (
            file,
            target.start_point.row + 1,
            target.start_point.column,
        ):
            continue
        root = sources[defined][0].root_node
        name = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        assignment = name.parent if name is not None else None
        if (
            assignment is not None
            and assignment.type == "assignment"
            and assignment.child_by_field_name("left") == name
            and assignment.child_by_field_name("right") is not None
            # A settings field reads what its read above names, or an
            # unknown variable: its Field arguments are not its value.
            and not _is_setting(indexed, sources, defined, assignment)
        ):
            found |= variables_of(
                defined,
                assignment.child_by_field_name("right"),
                indexed,
                reads,
                sources,
                depth + 1,
            )
    return found


def _is_setting(indexed, sources, file, assignment):
    """Whether ``assignment`` of ``file`` is a field of a settings class."""
    statement = assignment.parent
    if statement is None or statement.parent is None:
        return False
    if statement.parent.type != "block":
        return False
    modules = ModuleConstants(indexed, sources)
    cls = modules._class_of(file, assignment)
    return cls is not None and modules._settings_class(file, cls) is not None
