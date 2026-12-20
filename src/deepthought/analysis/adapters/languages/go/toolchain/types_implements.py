"""Go interface implementations as the Go type checker decides them.

gofacts type-checks each module of the repository and, for every named type
and every interface with methods that the module's packages and the
packages they import declare in the repository, asks ``types.Implements``
whether the type (or a pointer to it) implements the interface: the
compiler's own rule, with promoted methods, embedded interfaces and
identical signatures. Each interface method dispatches to the method the
type's method set selects for it, promoted from an embedded type or not.

This covers what the other two rules leave out: an interface a consumer package
declares for the methods it needs, satisfied by a type of another module of the
repository that a replace directive points to; a type that gets its methods
from an embedded type; types whose packages have in-package tests (see
``deepthought.analysis.tools.scip.implements``); and fakes declared in test
files, read from each package's test variant. Declarations are matched by file,
line and name.
"""

from dataclasses import dataclass

from .. import facts as go_facts
from deepthought.analysis.tools.tree_sitter.imports import _go_modules

GO_TYPES_IMPLEMENTATION = "gofacts.go-types-implementation"


@dataclass(frozen=True)
class GoTypesImplementations:
    # (type id, interface id), sorted.
    implements: tuple[tuple[str, str], ...]
    # (interface method id, method id), sorted.
    dispatches: tuple[tuple[str, str], ...]
    # Go files the type checker read: the method-set rule does not run for
    # their types.
    checked: frozenset[str]


NONE = GoTypesImplementations((), (), frozenset())


def _declarations(result):
    """Definition ids by (file, line, last name)."""
    found = {}
    for d in result.definitions:
        key = (d.file, d.line, d.symbol.rsplit(".", 1)[-1])
        found.setdefault(key, []).append(d.id)
    return {key: ids[0] for key, ids in found.items() if len(ids) == 1}


def bind(result, facts) -> GoTypesImplementations:
    """The implementations of ``facts`` (a ``go_facts.GoFacts``) between
    declarations of ``result``."""
    declared = _declarations(result)
    implements, dispatches = set(), set()
    for item in facts.implementations:
        type_id, interface_id = declared.get(item.type), declared.get(item.interface)
        if type_id is None or interface_id is None:
            continue
        implements.add((type_id, interface_id))
        for interface_method, method in item.dispatches:
            pair = declared.get(interface_method), declared.get(method)
            # A method a type gets from an embedded interface is that
            # interface's own method: no dispatch to itself.
            if None not in pair and pair[0] != pair[1]:
                dispatches.add(pair)
    return GoTypesImplementations(
        tuple(sorted(implements)), tuple(sorted(dispatches)), frozenset(facts.checked)
    )


def checked_facts(root, result):
    """The type checker's facts (``go_facts.GoFacts``) for the Go files of
    ``result``, analyzed from ``root``; None without Go files or a Go
    toolchain."""
    languages = {item.file: item.language for item in result.coverage}
    files = sorted(f for f, language in languages.items() if language == "go")
    modules = [directory for directory, _ in _go_modules(result)]
    if not files or not modules:
        return None
    try:
        return go_facts.collect(root, files, modules)
    except (go_facts.GoMissing, go_facts.GoVersionUnreadable):
        return None


def collect(root, result) -> GoTypesImplementations:
    """The type checker's implementations among the Go declarations of
    ``result``, analyzed from ``root``; none without a Go toolchain."""
    facts = checked_facts(root, result)
    return NONE if facts is None else bind(result, facts)
