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
    (``environment_reads.environment_value``)."""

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
        if place in self.constants and node.type != "call_expression":
            return self.constants[place]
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
