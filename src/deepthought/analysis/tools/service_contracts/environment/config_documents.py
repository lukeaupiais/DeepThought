"""Values of configuration key paths in the configuration files a
repository holds.

Code that decodes its configuration from a file reads each value by a key
path (``cfg.KafkaTopics.Orders.Name`` read through a struct the repository
decodes its configuration into is ``kafkatopics.orders.name``). The
repository's own configuration documents (YAML, JSON and TOML files that
are not build, package, deployment or tool manifests) give the value at
that path: from the documents nearest the reading file (the deepest
directory holding both) that set it. Keys are matched without case, as the
configuration libraries match them.
"""

from __future__ import annotations

import json
import re
import os
import posixpath
from dataclasses import dataclass

from deepthought.analysis.tools.components.deploy_facts import PLACEHOLDER
from ..values.folding import ITEMS, Folder, lists_folding

_SUFFIXES = (".yaml", ".yml", ".json", ".toml")
# Directories that hold no configuration the repository's code loads.
_SKIPPED_DIRECTORIES = frozenset(
    {"node_modules", "vendor", "testdata", "__pycache__", "dist", "build"}
)
# Files that configure tools, packages or builds, not the code.
_SKIPPED_FILES = frozenset(
    {
        "package.json",
        "package-lock.json",
        "composer.json",
        "composer.lock",
        "pyproject.toml",
        "poetry.lock",
        "cargo.toml",
        "cargo.lock",
        "pnpm-lock.yaml",
        "yarn.lock",
        "pnpm-workspace.yaml",
        "lerna.json",
        "nx.json",
        "turbo.json",
        "angular.json",
        "project.json",
        "tslint.json",
        "renovate.json",
        "chart.yaml",
        "kustomization.yaml",
        "kustomization.yml",
        "skaffold.yaml",
        "buf.yaml",
        "buf.gen.yaml",
        "buf.work.yaml",
        "codecov.yml",
        "mkdocs.yml",
    }
)
_LIMIT = 512 * 1024  # bytes read of one file


@dataclass(frozen=True)
class ConfigValue:
    """A scalar a configuration document sets at a key path."""

    file: str  # repository-relative path of the document
    value: str


def _skipped_file(name):
    lower = name.lower()
    return (
        lower in _SKIPPED_FILES
        or lower.startswith(("tsconfig", "jsconfig", "docker-compose", "compose."))
        or lower.endswith((".lock.json", ".schema.json"))
        or ".eslintrc" in lower
    )


def _manifest(document):
    """Whether a parsed document is a deployment or API manifest
    (Kubernetes objects, OpenAPI and JSON Schema documents), which code does
    not decode as its configuration."""
    if not isinstance(document, dict):
        return True
    keys = {str(k).lower() for k in document}
    return (
        {"apiversion", "kind"} <= keys
        or "openapi" in keys
        or "swagger" in keys
        or "$schema" in keys
    )


def _parse(name, text):
    """The documents of one file, [] when it is not valid."""
    lower = name.lower()
    try:
        if lower.endswith(".json"):
            return [json.loads(text)]
        if lower.endswith(".toml"):
            from deepthought.analysis.adapters.languages.python.runtime import (
                _toml_parser,
            )

            toml = _toml_parser()
            return [] if toml is None else [toml.loads(text)]
        import yaml

        return list(yaml.safe_load_all(text))
    except Exception:  # noqa: BLE001 - any file that does not parse is skipped
        return []


def _scalar(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _flatten(value, prefix, into):
    """Every scalar under a mapping, by lowercased key path."""
    if isinstance(value, dict):
        for key, inner in value.items():
            path = f"{prefix}.{str(key).lower()}" if prefix else str(key).lower()
            _flatten(inner, path, into)
        return
    scalar = _scalar(value)
    if scalar is not None and prefix:
        into.setdefault(prefix, scalar)


class ConfigDocuments:
    """The configuration documents of a repository, read when first asked."""

    def __init__(self, root):
        self.root = os.fspath(root)
        self._documents = None  # [(relative path, {key path: value})]
        self._parsed = {}  # {relative path: [parsed document]}

    def _load(self):
        found = []
        for directory, directories, files in os.walk(self.root):
            directories[:] = sorted(
                d
                for d in directories
                if not d.startswith(".") and d not in _SKIPPED_DIRECTORIES
            )
            for name in sorted(files):
                if not name.lower().endswith(_SUFFIXES) or _skipped_file(name):
                    continue
                path = os.path.join(directory, name)
                try:
                    if os.path.getsize(path) > _LIMIT:
                        continue
                    with open(path, encoding="utf-8", errors="replace") as handle:
                        text = handle.read()
                except OSError:
                    continue
                keys = {}
                parsed = _parse(name, text)
                for document in parsed:
                    if not _manifest(document):
                        _flatten(document, "", keys)
                relative = os.path.relpath(path, self.root).replace(os.sep, "/")
                if parsed:
                    self._parsed[relative] = parsed
                if keys:
                    found.append((relative, keys))
        self._documents = found

    def parsed(self, relative):
        """The documents of the configuration file at the repository-relative
        path ``relative`` as its parser gives them, None when the repository
        holds no such configuration file (or it does not parse)."""
        if self._documents is None:
            self._load()
        return self._parsed.get(relative)

    def values(self, key, file):
        """The ConfigValues the documents nearest ``file`` set at ``key``
        (a dotted key path): of the documents that set it, those in the
        deepest directory that also holds ``file``; [] when none does."""
        if self._documents is None:
            self._load()
        key = key.lower()
        found = [
            (relative, keys[key]) for relative, keys in self._documents if key in keys
        ]
        if not found:
            return []
        here = posixpath.dirname(file).split("/") if posixpath.dirname(file) else []

        def shared(relative):
            parts = posixpath.dirname(relative).split("/")
            parts = [] if parts == [""] else parts
            depth = 0
            for mine, theirs in zip(here, parts):
                if mine != theirs:
                    break
                depth += 1
            return depth

        deepest = max(shared(relative) for relative, _ in found)
        return [
            ConfigValue(relative, value)
            for relative, value in found
            if shared(relative) == deepest
        ]

    def value(self, key, file):
        """The one text the nearest documents set at ``key`` for ``file``,
        PLACEHOLDER when they set none or differ."""
        texts = {v.value for v in self.values(key, file)}
        return texts.pop() if len(texts) == 1 else PLACEHOLDER


class ConstantItems(tuple):
    """The elements of a []string literal of constants a struct field
    holds (gofacts ``constant_items``)."""


# The methods whose return is being folded (a method returning what it
# returns again is not followed).
_RETURNING = set()


class GoValueReads:
    """What the Go type checker knows of one file's expressions, for
    folding: ``configs`` ({(line, 0-based column): key path}) are where its
    expressions read a configuration key (gofacts ``config_value``), and
    ``constants`` ({(line, 0-based column): text}) where a name stands for
    a string constant (``constant_value``), and ``environment``
    ({(line, 0-based column, whether a call): (variable, fallback)}) where one reads an
    environment variable (``env_value``: a field an env library or a single
    write sets, a helper call). A configuration read folds to the one text
    the documents nearest the file set at the key, and adds the values used
    to ``used`` as (key path, document, text); an environment read to what
    ``resolve(variable, fallback)`` gives where the file runs
    (``environment_reads.environment_value``). ``parameters`` ({(line,
    0-based column): (constructor, index)}) are reads of fields a
    constructor sets from its parameter (``field_param``), and ``returns``
    ({(line, 0-based column): method}) calls of a concrete type's method
    whose body is one return of a string or []string (``method_return``):
    the call folds to that expression, folded in the method's file
    (``contents``: {file: content}). A field holding a []string literal of
    constants (``constant_items``) folds to its items where lists fold."""

    def __init__(
        self,
        documents,
        file,
        configs,
        constants,
        used,
        environment=None,
        resolve=None,
        parameters=None,
        trees=None,
        function_files=None,
        returns=None,
        contents=None,
    ):
        self.documents = documents
        self.file = file
        self.configs = configs
        self.constants = constants
        self.used = used
        self.environment = environment or {}
        self.resolve = resolve
        self.parameters = parameters or {}
        self.trees = trees or {}
        self.function_files = function_files if function_files is not None else {}
        self.returns = returns or {}
        self.contents = contents or {}

    def _function(self, file, line, column):
        """The Go function or method declaration of ``file`` whose name
        starts at (line, 0-based column)."""
        tree = self.trees.get(file)
        if tree is None:
            return None
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("function_declaration", "method_declaration"):
                name = node.child_by_field_name("name")
                if name is not None and (
                    name.start_point.row + 1,
                    name.start_point.column,
                ) == (line, column):
                    return node
                continue
            stack.extend(node.named_children)
        return None

    def _returned(self, file, line, column, folder):
        """What the method of ``file`` whose name starts at (line, 0-based
        column) returns: its one return expression folded in its own file,
        with the parameters the caller's ``folder`` knows (a field its
        constructor sets folds through the constructor's callers)."""
        function = self._function(file, line, column)
        content = self.contents.get(file)
        if function is None or content is None or (file, function.id) in _RETURNING:
            return None
        body = function.child_by_field_name("body")
        statements = [
            c
            for c in (body.named_children if body is not None else ())
            if c.type != "comment"
        ]
        if len(statements) == 1 and statements[0].type == "statement_list":
            statements = [
                c for c in statements[0].named_children if c.type != "comment"
            ]
        if len(statements) != 1 or statements[0].type != "return_statement":
            return None
        results = [c for c in statements[0].named_children if c.type != "comment"]
        if len(results) != 1 or results[0].type != "expression_list":
            expression = results[0] if len(results) == 1 else None
        else:
            values = [c for c in results[0].named_children if c.type != "comment"]
            expression = values[0] if len(values) == 1 else None
        if expression is None:
            return None
        inner = Folder("go", self.trees[file].root_node, content)
        if folder is not None:
            # One fold: the caller's parameters, and those this one meets.
            inner.substitutions = folder.substitutions
            inner.parameters_seen = folder.parameters_seen
        _RETURNING.add((file, function.id))
        try:
            return inner.evaluate(expression)
        finally:
            _RETURNING.discard((file, function.id))

    def value(self, node, folder=None):
        if node.type not in ("identifier", "selector_expression", "call_expression"):
            return None
        place = (node.start_point.row + 1, node.start_point.column)
        parameter = (
            self.parameters.get(place) if node.type == "selector_expression" else None
        )
        if parameter is not None and folder is not None:
            # A field its constructor sets from a parameter: the value the
            # constructor's callers pass (fold_through_calls).
            (file, line, column), index = parameter
            function = self._function(file, line, column)
            if function is not None:
                self.function_files[function.id] = file
                passed = folder.substitutions.get(function.id)
                if passed is None:
                    folder.parameters_seen[function.id] = function
                    folder.indexes_seen.setdefault(function.id, set()).add(index)
                    return PLACEHOLDER
                found = passed.get(index)
                return PLACEHOLDER if found is None else found
        if node.type == "call_expression" and place in self.returns:
            found = self._returned(*self.returns[place], folder)
            if found is not None:
                return found
        if place in self.constants and node.type != "call_expression":
            found = self.constants[place]
            if isinstance(found, ConstantItems):
                # A list folds only where a list is a value a caller uses.
                return ITEMS.join(found) if lists_folding() else PLACEHOLDER
            return found
        read = self.environment.get((*place, node.type == "call_expression"))
        if read is not None and self.resolve is not None:
            return self.resolve(*read)
        if node.type == "call_expression":
            return None
        key = self.configs.get(place)
        if key is None or node.type != "selector_expression":
            return None
        found = self.documents.values(key, self.file)
        texts = {v.value for v in found}
        if len(texts) != 1:
            return None
        text = texts.pop()
        self.used.extend((key, v.file, text) for v in found)
        return text


class FileConfig:
    """The configuration values one file's code reads by key path, and the
    shared list of (key path, document, text) of the values read."""

    def __init__(self, documents, file, used):
        self.documents = documents
        self.file = file
        self.used = used

    def values(self, key):
        return self.documents.values(key, self.file)


# -- Python -------------------------------------------------------------------

# The loaders that parse a whole configuration document into Python values,
# as scip-python names them (the package field aside): {descriptor: kind}.
# A YAML loader parses JSON documents too.
_PYTHON_LOADERS = re.compile(
    r" (?P<module>yaml|json|tomllib|tomli|toml)/"
    r"(?P<name>safe_load|load|full_load|unsafe_load|loads)\(\)\.$"
)
_LOADER_KINDS = {
    ("yaml", "safe_load"): "yaml",
    ("yaml", "load"): "yaml",
    ("yaml", "full_load"): "yaml",
    ("yaml", "unsafe_load"): "yaml",
    ("json", "load"): "json",
    ("json", "loads"): "json",
    ("tomllib", "load"): "toml",
    ("tomllib", "loads"): "toml",
    ("tomli", "load"): "toml",
    ("tomli", "loads"): "toml",
    ("toml", "load"): "toml",
    ("toml", "loads"): "toml",
}
_KIND_SUFFIXES = {
    "yaml": (".yaml", ".yml", ".json"),
    "json": (".json",),
    "toml": (".toml",),
}
# Functions that open a file for reading: builtins.open, io.open, codecs.open.
_OPEN = re.compile(r" (?:builtins|io|codecs)/open\(\)\.$")
# os.path's functions (scip-python names them in posixpath or ntpath).
_OS_PATH = re.compile(r" (?:posixpath|ntpath|genericpath|os/path|os\.path)/\w+\(\)\.$")
_OS_GETCWD = re.compile(r" os/getcwd\(\)\.$")
# pathlib's path classes, and their members.
_PATHLIB = re.compile(r" pathlib/(?:Pure)?(?:Posix|Windows)?Path#")
_PATH_CLASS = re.compile(r" pathlib/(?:Pure)?(?:Posix|Windows)?Path#$")
_MAX_DEPTH = 12
# Expressions a path is built by, and those that fold to its text.
_PATH_VALUES = ("call", "binary_operator", "attribute", "subscript", "identifier")
_TEXT_VALUES = (
    "string",
    "concatenated_string",
    "identifier",
    "binary_operator",
    "call",
    "attribute",
)


class _Absent:
    """A ``.get(key, default)`` of a key the document does not set: the
    default node, folded where the read is."""

    def __init__(self, default):
        self.default = default


class PythonConfigReads:
    """Python reads of values from a configuration document the code loads
    itself, for folding (``folding.config_values``).

    A loader call (``yaml.safe_load``/``load``/``full_load``,
    ``json.load``/``loads``, ``tomllib``/``tomli``/``toml``'s ``load``/
    ``loads``, as the scip-python index resolves the call) given a file
    opened for reading (``open``, ``Path.open``), its contents (``read()``,
    ``Path.read_text``) or, for ``toml.load``, its path, holds the document
    of that file when the path is fixed: text that folds, ``__file__``, or
    ``pathlib``/``os.path`` joins, parents and dirnames of them. A path
    anchored at ``__file__`` names one file; a relative one is read from
    the working directory, which is taken to be the directory of the
    reading file or one above it, when exactly one of those holds the
    document. A path read where the program runs (argv, an environment
    variable without a default, a request) is not fixed: the read is not
    folded.

    The mapping is followed through names bound once to it (in the
    function, the module, a module that defines a name the reading file
    imports, or a module name assigned only in functions that declare it
    ``global`` besides ``None``), calls of functions whose only ``return``
    gives it, subscripts with a key that folds (``cfg["mqtt"]["topic"]``)
    and ``.get(key[, default])`` (the default when the document does not
    set the key). A scalar folds to its text as Python formats it; a list
    of strings to its items where lists fold. Each value read adds (key
    path, document, text) to ``used``."""

    def __init__(self, documents, indexed, sources, used):
        self.documents = documents
        self.indexed = indexed
        self.sources = sources  # {file: (tree, content)}
        self.used = used
        self.file_of = {id(content): file for file, (_, content) in sources.items()}
        self._folders = {}
        self._loaded = {}

    def value(self, node, folder):
        if node.type == "call":
            function = node.child_by_field_name("function")
            if (
                function is None
                or function.type != "attribute"
                or _text(function.child_by_field_name("attribute"), folder.content)
                != "get"
            ):
                return None
        elif node.type != "subscript":
            return None
        file = self.file_of.get(id(folder.content))
        if file is None:
            return None
        found = self._reference(file, folder, node, 0, set())
        if found is None:
            return None
        document, keys, value = found
        if isinstance(value, _Absent):
            return None if value.default is None else folder.evaluate(value.default)
        key = ".".join(str(k) for k in keys)
        scalar = _python_scalar(value)
        if scalar is not None:
            self.used.append((key, document, scalar))
            return scalar
        from ..values.folding import ITEMS, lists_folding

        if (
            isinstance(value, list)
            and value
            and all(isinstance(v, str) for v in value)
            and lists_folding()
        ):
            self.used.extend((key, document, v) for v in value)
            return ITEMS.join(value)
        return None

    # -- the mapping ----------------------------------------------------------

    def _folder(self, file):
        """A folder of ``file`` under the readers in force (a folder takes
        them when made)."""
        from ..values import folding

        tree, content = self.sources[file]
        key = (
            file,
            id(folding._MODULES.get(id(content))),
            id(folding._ENVIRONMENT.get(id(content))),
        )
        folder = self._folders.get(key)
        if folder is None:
            folder = self._folders[key] = folding.Folder(
                "python", tree.root_node, content
            )
        return folder

    def _reference(self, file, folder, node, depth, active):
        """(document, key path, value) of the part of a loaded
        configuration document ``node`` evaluates to, else None."""
        if node is None or depth > _MAX_DEPTH:
            return None
        marker = (file, node.id, id(folder))
        if marker in active:
            return None
        active = active | {marker}
        kind = node.type
        if kind == "parenthesized_expression" and len(node.named_children) == 1:
            return self._reference(file, folder, node.named_children[0], depth, active)
        if kind == "subscript":
            subscripts = node.children_by_field_name("subscript")
            if len(subscripts) != 1:
                return None
            owner = self._reference(
                file, folder, node.child_by_field_name("value"), depth + 1, active
            )
            return self._item(folder, owner, subscripts[0], None, False)
        if kind == "call":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if function is None or arguments is None:
                return None
            passed = [c for c in arguments.named_children if c.type != "comment"]
            if (
                function.type == "attribute"
                and _text(function.child_by_field_name("attribute"), folder.content)
                == "get"
                and 1 <= len(passed) <= 2
                and all(c.type != "keyword_argument" for c in passed)
            ):
                owner = self._reference(
                    file,
                    folder,
                    function.child_by_field_name("object"),
                    depth + 1,
                    active,
                )
                if owner is None:
                    return None
                default = passed[1] if len(passed) == 2 else None
                return self._item(folder, owner, passed[0], default, True)
            loader = self._loader(file, function)
            if loader is not None:
                return self._load(file, folder, node, loader, passed, depth, active)
            return self._returned(file, folder, node, function, passed, depth, active)
        if kind in ("identifier", "attribute"):
            found = self._name(file, folder, node, depth)
            if found is None:
                return None
            file, folder, value = found
            return self._reference(file, folder, value, depth + 1, active)
        return None

    def _item(self, folder, owner, key_node, default, get):
        if owner is None:
            return None
        document, keys, value = owner
        if isinstance(value, _Absent):
            return None
        if key_node.type == "integer":
            try:
                key = int(_text(key_node, folder.content), 0)
            except ValueError:
                return None
        else:
            from ..routes.http import PLACEHOLDER

            key = folder.evaluate(key_node)
            if not isinstance(key, str) or PLACEHOLDER in key:
                return None
        if isinstance(value, dict) and not isinstance(key, int):
            if key in value:
                return document, (*keys, key), value[key]
        elif isinstance(value, list) and isinstance(key, int) and not get:
            if -len(value) <= key < len(value):
                return document, (*keys, key), value[key]
            return None
        else:
            return None
        # A key the document does not set: .get gives its default.
        return (document, (*keys, key), _Absent(default)) if get else None

    def _name(self, file, folder, node, depth):
        """(file, folder, value node) of what a name or a module attribute
        is bound to once: in the scopes around it, as a module-level name
        assigned only in functions declaring it ``global`` (besides
        ``None``), or in the module that defines it (the index resolving
        the reference)."""
        if node.type == "identifier":
            found = folder.binding(node)
            if found is not None:
                return file, folder, found[1]
            value = _global_value(folder, node)
            if value is not None:
                return file, folder, value
            if _bound_in_file(folder, node):
                return None
            target = node
        else:
            owner = node.child_by_field_name("object")
            if owner is None or _text(owner, folder.content) in ("self", "cls"):
                return None
            target = node.child_by_field_name("attribute")
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined == file or defined not in self.sources:
            return None
        module = self._folder(defined)
        name = module.root.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        if name is None or name.type != "identifier":
            return None
        if module.scope_of(name) is not module.root:
            return None
        found = module.binding(name)
        if found is not None:
            return defined, module, found[1]
        value = _global_value(module, name)
        return None if value is None else (defined, module, value)

    def _returned(self, file, folder, node, function, passed, depth, active):
        """The mapping a call of a function of the repository returns when
        the function's one ``return`` gives it."""
        if any(c.type in ("list_splat", "dictionary_splat") for c in passed):
            return None
        target = (
            function.child_by_field_name("attribute")
            if function.type == "attribute"
            else function
            if function.type == "identifier"
            else None
        )
        if target is None:
            return None
        sites = self.indexed.definition_sites(
            file, target.start_point.row + 1, target.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined not in self.sources:
            return None
        module = self._folder(defined)
        name = module.root.descendant_for_point_range(
            (line - 1, column), (line - 1, column)
        )
        definition = name.parent if name is not None else None
        if (
            definition is None
            or definition.type != "function_definition"
            or definition.child_by_field_name("name") != name
        ):
            return None
        returns = _returns(definition)
        if len(returns) != 1:
            return None
        values = [c for c in returns[0].named_children if c.type != "comment"]
        if len(values) != 1:
            return None
        arguments = {}
        for index, argument in enumerate(passed):
            if argument.type == "keyword_argument":
                return None
            arguments[index] = folder.evaluate(argument)
        if function.type == "attribute" and arguments:
            return None  # a method's arguments start after its receiver
        called = module.with_arguments(definition, arguments)
        called.modules = module.modules
        return self._reference(defined, called, values[0], depth + 1, active)

    # -- the document ---------------------------------------------------------

    def _symbols(self, file, node):
        if node is None:
            return ()
        return (
            self.indexed.symbols(
                file, node.start_point.row + 1, node.start_point.column
            )
            or ()
        )

    def _loader(self, file, function):
        """The kind of document the loader called is, None if not one."""
        target = (
            function.child_by_field_name("attribute")
            if function.type == "attribute"
            else function
        )
        for symbol in self._symbols(file, target):
            match = _PYTHON_LOADERS.search(symbol)
            if match is not None:
                return _LOADER_KINDS.get((match["module"], match["name"]))
        return None

    def _load(self, file, folder, node, kind, passed, depth, active):
        source = next(
            (
                c.child_by_field_name("value")
                if c.type == "keyword_argument"
                and _text(c.child_by_field_name("name"), folder.content)
                in ("stream", "fp", "s", "f", "o")
                else c
                for c in passed[:1]
            ),
            None,
        )
        if source is None or source.type == "keyword_argument":
            return None
        cached = (file, node.id) if not folder.substitutions else None
        if cached is not None and cached in self._loaded:
            return self._loaded[cached]
        found = None
        located = self._stream(file, folder, source, 0, active)
        if located is None and kind == "toml":
            # toml.load takes a path too.
            located = self._path(file, folder, source, 0)
        relative = self._file(file, located)
        if relative is not None and relative.lower().endswith(_KIND_SUFFIXES[kind]):
            parsed = self.documents.parsed(relative)
            if parsed is not None and len(parsed) == 1:
                found = (relative, (), parsed[0])
        if cached is not None:
            self._loaded[cached] = found
        return found

    def _stream(self, file, folder, node, depth, active):
        """The path (``_path``) of the file a stream or its contents comes
        from: ``open(path)``, ``Path.open()``, ``.read()`` of a stream,
        ``Path.read_text()``/``read_bytes()``, and names bound to them (by
        ``with ... as name`` too)."""
        if node is None or depth > _MAX_DEPTH:
            return None
        if node.type == "identifier":
            value = _with_target(folder, node)
            if value is None:
                found = folder.binding(node)
                value = None if found is None else found[1]
            return (
                None
                if value is None
                else self._stream(file, folder, value, depth + 1, active)
            )
        if node.type == "await" and node.named_children:
            return None
        if node.type != "call":
            return None
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        passed = [
            c
            for c in (arguments.named_children if arguments is not None else ())
            if c.type != "comment"
        ]
        if function is None:
            return None
        if function.type == "attribute":
            method = _text(function.child_by_field_name("attribute"), folder.content)
            owner = function.child_by_field_name("object")
            symbols = self._symbols(file, function.child_by_field_name("attribute"))
            if method == "read" and not passed:
                return self._stream(file, folder, owner, depth + 1, active)
            if method in ("open", "read_text", "read_bytes") and any(
                _PATHLIB.search(s) for s in symbols
            ):
                if method == "open" and not self._reading(folder, passed, 0):
                    return None
                return self._path(file, folder, owner, depth + 1)
        if any(_OPEN.search(s) for s in self._symbols(file, _callee(function))):
            if not passed or passed[0].type == "keyword_argument":
                return None
            if not self._reading(folder, passed, 1):
                return None
            return self._path(file, folder, passed[0], depth + 1)
        return None

    def _reading(self, folder, passed, index):
        """Whether the mode argument (positional ``index`` or ``mode=``)
        opens the file for reading."""
        from ..routes.http import PLACEHOLDER

        mode = None
        for i, argument in enumerate(passed):
            if argument.type == "keyword_argument":
                if _text(argument.child_by_field_name("name"), folder.content) == (
                    "mode"
                ):
                    mode = argument.child_by_field_name("value")
            elif i == index:
                mode = argument
        if mode is None:
            return True
        text = folder.evaluate(mode)
        return PLACEHOLDER not in text and not set(text) & set("wax+")

    def _path(self, file, folder, node, depth):
        """A path an expression gives: ("file", repository-relative path)
        when anchored at ``__file__``, ("cwd", text) for a path relative to
        the working directory, else None."""
        if node is None or depth > _MAX_DEPTH:
            return None
        from ..routes.http import PLACEHOLDER

        kind = node.type
        if kind == "parenthesized_expression" and len(node.named_children) == 1:
            return self._path(file, folder, node.named_children[0], depth + 1)
        if kind == "identifier":
            if _text(node, folder.content) == "__file__":
                return "file", file
            bound = folder.binding(node)
            if bound is not None:
                bound = file, folder, bound[1]
            elif not _bound_in_file(folder, node):
                bound = self._name(file, folder, node, depth)
            if bound is not None and bound[2].type in _PATH_VALUES:
                found = self._path(bound[0], bound[1], bound[2], depth + 1)
                if found is not None:
                    return found
        elif kind == "binary_operator":
            operator = node.child_by_field_name("operator")
            if operator is not None and _text(operator, folder.content) == "/":
                left = self._path(
                    file, folder, node.child_by_field_name("left"), depth + 1
                )
                right = self._path(
                    file, folder, node.child_by_field_name("right"), depth + 1
                )
                return _join(left, right)
        elif kind == "attribute":
            name = node.child_by_field_name("attribute")
            if _text(name, folder.content) == "parent" and any(
                _PATHLIB.search(s) for s in self._symbols(file, name)
            ):
                return _parent(
                    self._path(
                        file, folder, node.child_by_field_name("object"), depth + 1
                    )
                )
        elif kind == "subscript":
            owner = node.child_by_field_name("value")
            subscripts = node.children_by_field_name("subscript")
            if (
                owner is not None
                and owner.type == "attribute"
                and len(subscripts) == 1
                and subscripts[0].type == "integer"
                and _text(owner.child_by_field_name("attribute"), folder.content)
                == "parents"
                and any(
                    _PATHLIB.search(s)
                    for s in self._symbols(file, owner.child_by_field_name("attribute"))
                )
            ):
                found = self._path(
                    file, folder, owner.child_by_field_name("object"), depth + 1
                )
                for _ in range(int(_text(subscripts[0], folder.content)) + 1):
                    found = _parent(found)
                return found
        elif kind == "call":
            found = self._path_call(file, folder, node, depth)
            if found is not False:
                return found
        if kind in _TEXT_VALUES:
            # Text: a literal, a name of one, a join, a read of an
            # environment variable that has a value where the file runs.
            value = folder.evaluate(node)
            if isinstance(value, str) and PLACEHOLDER not in value and value:
                return "cwd", value
        return None

    def _path_call(self, file, folder, node, depth):
        """``_path`` of a call; False when the call is none of the path
        functions."""
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            return False
        passed = [c for c in arguments.named_children if c.type != "comment"]
        if any(c.type in ("keyword_argument", "list_splat") for c in passed):
            return None
        callee = _callee(function)
        symbols = self._symbols(file, callee)
        name = _text(callee, folder.content)
        if any(_PATH_CLASS.search(s) for s in symbols):
            found = ("cwd", ".")
            for argument in passed:
                found = _join(found, self._path(file, folder, argument, depth + 1))
            return found
        if any(_OS_GETCWD.search(s) for s in symbols):
            return "cwd", "."
        if any(_OS_PATH.search(s) for s in symbols):
            if name == "join" and passed:
                found = self._path(file, folder, passed[0], depth + 1)
                for argument in passed[1:]:
                    found = _join(found, self._path(file, folder, argument, depth + 1))
                return found
            if len(passed) != 1:
                return None
            inner = self._path(file, folder, passed[0], depth + 1)
            if name == "dirname":
                return _parent(inner)
            if name in ("abspath", "realpath", "normpath"):
                return inner
            return None
        if function.type == "attribute" and any(_PATHLIB.search(s) for s in symbols):
            owner = function.child_by_field_name("object")
            if name == "cwd" and not passed:
                return "cwd", "."
            if name in ("resolve", "absolute") and not passed:
                return self._path(file, folder, owner, depth + 1)
            if name == "joinpath":
                found = self._path(file, folder, owner, depth + 1)
                for argument in passed:
                    found = _join(found, self._path(file, folder, argument, depth + 1))
                return found
            return None
        return False

    def _file(self, file, located):
        """The repository-relative path of the configuration file a path
        names, None when it names none (or more than one could be meant)."""
        if located is None:
            return None
        anchor, path = located
        if path.startswith("/") or path.startswith("~"):
            return None
        if anchor == "file":
            relative = posixpath.normpath(path)
            if relative.startswith("../") or relative == "..":
                return None
            return relative if self.documents.parsed(relative) is not None else None
        # Relative to the working directory: the reading file's directory or
        # one above it.
        directory = posixpath.dirname(file)
        found = set()
        while True:
            relative = posixpath.normpath(posixpath.join(directory or ".", path))
            if (
                not relative.startswith("../")
                and relative != ".."
                and self.documents.parsed(relative) is not None
            ):
                found.add(relative)
            if not directory:
                break
            directory = posixpath.dirname(directory)
        return found.pop() if len(found) == 1 else None


def _text(node, content):
    if node is None:
        return ""
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _callee(function):
    if function.type == "attribute":
        return function.child_by_field_name("attribute")
    return function


def _python_scalar(value):
    """A value's text as Python formats it, None for a mapping, list or
    None."""
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _join(base, part):
    if base is None or part is None:
        return None
    if part[0] == "file":
        return part
    if part[1].startswith("/"):
        return None  # an absolute path outside the repository
    return base[0], posixpath.join(base[1], part[1])


def _parent(path):
    if path is None:
        return None
    anchor, text = path
    return anchor, posixpath.normpath(posixpath.join(text or ".", ".."))


def _returns(function):
    """The ``return`` statements of a function, not of functions or
    classes inside it."""
    found, stack = [], list(function.named_children)
    while stack:
        node = stack.pop()
        if node.type in ("function_definition", "lambda", "class_definition"):
            continue
        if node.type == "return_statement":
            found.append(node)
            continue
        stack.extend(node.named_children)
    return found


def _with_target(folder, node):
    """The context expression of the ``with ... as name`` that binds the
    identifier ``node``, when it is the scope's one binding of the name."""
    name = _text(node, folder.content)
    scope = folder.scope_of(node)
    bindings = folder._collect(scope).get(name)
    if not bindings or len(bindings) != 1 or bindings[0][0].type != "with_item":
        return None
    value = bindings[0][0].child_by_field_name("value")
    if value is None or value.type != "as_pattern":
        return None
    alias = value.child_by_field_name("alias")
    target = (
        alias.named_children[0] if alias is not None and alias.named_children else alias
    )
    if (
        target is None
        or target.type != "identifier"
        or _text(target, folder.content) != name
    ):
        return None
    expression = value.named_children[0] if value.named_children else None
    return expression


def _bound_in_file(folder, node):
    """Some scope of the file around ``node`` binds its name."""
    return folder._bound(node)


def _global_value(folder, node):
    """The value node of a module-level name the module binds only to None
    at its top level (or not at all) and once to a value in a function that
    declares it ``global``: a read through the name that a subscript or
    ``.get`` needs to succeed can only see that value."""
    from ..values.folding import _FUNCTIONS, _declares_global

    name = _text(node, folder.content)
    root = folder.root
    scope = folder.scope_of(node)
    while scope is not root:
        if folder._collect(scope).get(name):
            if not _declares_global(scope, name, folder.content):
                return None
            break
        scope = folder.scope_of(scope)
    values = []
    for _, value in folder._collect(root).get(name, ()):
        if value is None:
            return None
        if value.type != "none":
            values.append(value)
    stack = [root]
    while stack:
        current = stack.pop()
        if current.type in _FUNCTIONS["python"]:
            inner = folder._collect(current).get(name)
            if inner and _declares_global(current, name, folder.content):
                for _, value in inner:
                    if value is None:
                        return None
                    if value.type != "none":
                        values.append(value)
        stack.extend(current.named_children)
    return values[0] if len(values) == 1 else None


# node-config's file formats that are read here, in the order the package
# loads them (a later one overrides an earlier one of the same name).
_NODE_CONFIG_READ = (".json", ".toml", ".yaml", ".yml")
# Its other formats: code, or documents no parser here reads. A file of
# one of them may set any setting, so none is known where one is loaded.
_NODE_CONFIG_UNREAD = (
    ".js",
    ".cjs",
    ".mjs",
    ".ts",
    ".json5",
    ".jsonc",
    ".hjson",
    ".coffee",
    ".iced",
    ".cson",
    ".properties",
    ".xml",
)
_UNSET = "\x00unset"
_ABSENT = object()


def _at(document, parts):
    """The value a parsed document holds at a key path (keys as written),
    _ABSENT when it holds none."""
    for part in parts:
        if not isinstance(document, dict) or part not in document:
            return _ABSENT
        document = document[part]
    return document


class NodeConfig:
    """Settings of node-config (the npm package ``config``) as it reads
    them for a process started in a package's directory: the files of the
    configuration directory (``NODE_CONFIG_DIR``, by default ``config``
    under the package's directory) named ``default``, then the deployment
    (``NODE_CONFIG_ENV``, else ``NODE_ENV``; comma-separated names in
    order), then ``local`` and ``local-<deployment>``, each overriding the
    last; then the JSON of ``NODE_CONFIG``; then the variables
    ``custom-environment-variables`` maps settings to, where set.

    The environment is what the deployments running the reading file set
    (``resolve``, ``environment_reads.environment_value``). Where none sets
    the deployment name it is chosen at runtime, and only ``default`` and
    ``local`` are read: not the deployment's files, which may or may not
    apply. Instance (``NODE_APP_INSTANCE``) and host name files are not
    read. Keys are matched as written: node-config is case-sensitive."""

    def __init__(self, root):
        self.root = os.fspath(root)
        self._files = {}  # directory -> {base name: [file name]}
        self._parsed = {}  # relative path -> document or None

    def _package(self, file):
        """The nearest directory around ``file`` holding a package.json,
        else the repository's root ("")."""
        directory = posixpath.dirname(file)
        while directory:
            if os.path.isfile(os.path.join(self.root, directory, "package.json")):
                return directory
            directory = posixpath.dirname(directory)
        return ""

    def _named(self, directory, base):
        """[(relative path, document)] of the files ``base``.<format> of a
        configuration directory in loading order; None when one of them
        is of a format not read here or does not parse."""
        if directory not in self._files:
            names = {}
            try:
                entries = sorted(os.listdir(os.path.join(self.root, directory)))
            except OSError:
                entries = []
            for name in entries:
                stem, extension = posixpath.splitext(name)
                names.setdefault(stem, []).append(extension.lower())
            self._files[directory] = names
        extensions = self._files[directory].get(base, [])
        if any(e in _NODE_CONFIG_UNREAD for e in extensions):
            return None
        found = []
        for extension in _NODE_CONFIG_READ:
            if extension not in extensions:
                continue
            name = base + extension
            relative = posixpath.join(directory, name) if directory else name
            if relative not in self._parsed:
                try:
                    with open(
                        os.path.join(self.root, relative),
                        encoding="utf-8",
                        errors="replace",
                    ) as handle:
                        documents = _parse(name, handle.read(_LIMIT + 1))
                except OSError:
                    documents = []
                self._parsed[relative] = (
                    documents[0]
                    if len(documents) == 1 and isinstance(documents[0], dict)
                    else None
                )
            if self._parsed[relative] is None:
                return None
            found.append((relative, self._parsed[relative]))
        return found

    def setting(self, file, key, resolve):
        """(text, source) of the setting ``key`` (a dotted path) where the
        process reading it in ``file`` runs, source being the document
        that sets it (None for a variable); None when not known."""
        parts = key.split(".")
        directory = resolve("NODE_CONFIG_DIR", "./config")
        if (
            not directory
            or PLACEHOLDER in directory
            or os.pathsep in directory
            or posixpath.isabs(directory)
        ):
            return None
        directory = posixpath.normpath(
            posixpath.join(self._package(file) or ".", directory)
        )
        if directory == ".." or directory.startswith("../"):
            return None
        directory = "" if directory == "." else directory
        deployment = resolve("NODE_CONFIG_ENV", _UNSET)
        if deployment == _UNSET:
            deployment = resolve("NODE_ENV", _UNSET)
        if deployment == _UNSET or PLACEHOLDER in deployment:
            deployments = []  # chosen at runtime
        else:
            deployments = [d.strip() for d in deployment.split(",") if d.strip()]
        value, source = _ABSENT, None
        for base in (
            "default",
            *deployments,
            "local",
            *(f"local-{d}" for d in deployments),
        ):
            documents = self._named(directory, base)
            if documents is None:
                return None
            for relative, document in documents:
                found = _at(document, parts)
                if found is not _ABSENT:
                    value, source = found, relative
        overrides = resolve("NODE_CONFIG", _UNSET)
        if overrides != _UNSET:
            if PLACEHOLDER in overrides:
                return None
            try:
                found = _at(json.loads(overrides), parts)
            except ValueError:
                return None
            if found is not _ABSENT:
                value, source = found, None
        documents = self._named(directory, "custom-environment-variables")
        if documents is None:
            return None
        variable = None
        for _, document in documents:
            found = _at(document, parts)
            if isinstance(found, dict) and "__format" not in found:
                found = found.get("__name")
            if isinstance(found, str):
                variable = found
        text = None if value is _ABSENT else _scalar(value)
        if variable is not None:
            read = resolve(variable, _UNSET)
            if read != _UNSET:
                return None if PLACEHOLDER in read else (read, None)
        return None if text is None else (text, source)


class ScriptSettings:
    """Folds the reads of a configuration package's settings in one
    JavaScript/TypeScript file (``ts_facts.Setting`` by span) to the text
    the setting holds where the file runs (``folding.config_values``):
    node-config's from the repository's documents (``NodeConfig``),
    convict's and @nestjs/config's from the env variable their schema or
    registerAs factory reads, else its default. Each value
    used is added to ``used`` as (key path, document, text)."""

    def __init__(self, node_config, file, settings, resolve, used):
        self.node_config = node_config
        self.file = file
        self.settings = settings
        self.resolve = resolve
        self.used = used

    def value(self, node, folder=None):
        setting = self.settings.get((node.start_byte, node.end_byte))
        if setting is None:
            return None
        if setting.package == "config":
            found = self.node_config.setting(self.file, setting.key, self.resolve)
            if found is None:
                return PLACEHOLDER
            text, source = found
        else:
            text, source = setting.fallback, setting.declared
            if setting.variable is not None:
                # Units leaving the variable unset take the default, so
                # deployments that differ on setting it still agree when
                # those setting it give the default.
                text = self.resolve(setting.variable, setting.fallback)
                if text is None or text != setting.fallback:
                    source = None
            if text is None or PLACEHOLDER in text:
                return PLACEHOLDER
        if source is not None:
            self.used.append((setting.key, source, text))
        return text
