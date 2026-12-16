"""What language plugins contribute to the refactor tool.

``ENGINES``: a ``RefactorEngine`` for the files a language's refactoring
tool edits. The tool hands each request to the engine whose ``suffixes``
include the suffix of the request's file and whose ``operations`` include
its op.

- ``available()`` returns None when the engine can run here, else the
  reason it cannot (its tool is missing and cannot be installed).
- ``edit(root, request)`` performs ``request`` (an ``EditRequest``) in the
  workspace at ``root`` with the language's own tool, writing the changed,
  created and deleted files there, and returns an ``Outcome``. It must
  leave the workspace as it found it when it returns ``done=False``.

``GENERATORS``: a ``CodeGenerator`` for a code generator a repository
configures (a framework's or a language's own). ``find(root)`` returns a
``Generation`` for each configuration of it in the repository at
``root``: the configuration file, the contract files and directories it
reads, and the command that runs it as the repository configures it.
"""

from collections.abc import Callable
from dataclasses import dataclass

from deepthought.core.plugins import plugin_registry

ENGINES = "refactor.engines"
GENERATORS = "refactor.generators"


@dataclass(frozen=True)
class RefactorEngine:
    """``tool``: the refactoring tool it drives (shown in outcomes).
    ``suffixes``: file suffixes it edits (``".py"``). ``operations``: the
    ops it performs."""

    tool: str
    suffixes: tuple[str, ...]
    operations: frozenset
    edit: Callable
    available: Callable = lambda: None


def engines():
    """``(plugin, RefactorEngine)`` for each engine, in plugin load order."""
    return tuple((c.plugin, c.value) for c in plugin_registry.contributions(ENGINES))


def engine_for(file, op):
    """The first engine that edits ``file`` and performs ``op``, else None."""
    suffix = "." + file.rsplit(".", 1)[-1] if "." in file.rsplit("/", 1)[-1] else ""
    for _, engine in engines():
        if suffix in engine.suffixes and op in engine.operations:
            return engine
    return None


@dataclass(frozen=True)
class Generation:
    """One configured run of a generator. Paths are relative to the root:
    ``config``, the file that configures it; ``inputs``, the contract files
    and directories it reads (a directory covers every file under it);
    ``command``, the argument list that runs it, in ``cwd``."""

    tool: str
    config: str
    inputs: tuple[str, ...]
    command: tuple[str, ...]
    cwd: str = "."


@dataclass(frozen=True)
class CodeGenerator:
    """``tool``: the generator's name. ``find(root)``: its ``Generation``s
    in the repository at ``root``."""

    tool: str
    find: Callable


def generators():
    """``(plugin, CodeGenerator)`` for each generator, in plugin load order."""
    return tuple((c.plugin, c.value) for c in plugin_registry.contributions(GENERATORS))
