"""Python names that another module of the repository defines, folded to
the value that module gives them.

A name (``TOPIC`` after ``from app.config import TOPIC``) or a module
attribute (``config.TOPIC`` after ``from app import config``) is followed to
its definition as the scip-python index resolves the reference. When that
is a name another analyzed module binds exactly once at its top level by an
assignment, the name folds to the value of that assignment, as ``folding``
folds it in that module: literals, joins, its own constants and, under an
environment reader (``environment_reads.EnvironmentValues``), its
environment reads, resolved where the importing file runs. Anything else
(a class attribute, a function, a name bound twice, a file no index covers)
is left to the importing file's own folding.
"""

import re

from .environment_reads import EnvironmentValues
from .folding import Folder, text
from .http import PLACEHOLDER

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
                "python", root, content, folder.environment.resolve
            )
        if assignment.parent.parent != root:
            return self._setting(defined, name, assignment, module, folder, depth)
        bound = module.binding(name)
        if bound is None or bound[1] is None:
            return None
        return module.evaluate(bound[1], depth + 1)

    # -- pydantic settings ----------------------------------------------------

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
        content = self.sources[file][1]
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
                    if PLACEHOLDER in alias:
                        return PLACEHOLDER
                    variable = alias
                    break
            default = positional[0] if positional else keywords.get("default")
        fallback = None
        if default is not None and default.type not in ("none", "ellipsis"):
            fallback = module.evaluate(default, depth + 1)
        return folder.environment.resolve(
            variable, fallback, case_sensitive=config["case_sensitive"]
        )


# pydantic-settings (v2) and pydantic v1's BaseSettings, as scip-python
# names them.
_BASE_SETTINGS = re.compile(r"`pydantic(?:_settings)?(?:\.[\w.]+)?`/BaseSettings#")
_DEFAULT_CONFIG = {"env_prefix": "", "case_sensitive": False}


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
