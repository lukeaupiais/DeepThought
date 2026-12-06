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
import os
import posixpath
from dataclasses import dataclass

from ..deploy_facts import PLACEHOLDER
from .folding import ITEMS, Folder, lists_folding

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
            from ..python_runtime import _toml_parser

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
                for document in _parse(name, text):
                    if not _manifest(document):
                        _flatten(document, "", keys)
                if keys:
                    relative = os.path.relpath(path, self.root).replace(os.sep, "/")
                    found.append((relative, keys))
        self._documents = found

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
    convict's from its schema's env variable, else its default. Each value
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
                read = self.resolve(setting.variable, _UNSET)
                if read != _UNSET:
                    text, source = read, None
            if text is None or PLACEHOLDER in text:
                return PLACEHOLDER
        if source is not None:
            self.used.append((setting.key, source, text))
        return text
