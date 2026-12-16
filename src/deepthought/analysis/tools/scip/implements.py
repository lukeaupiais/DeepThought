"""Go interface implementations recorded by scip-go.

scip-go type-checks each package and records, on the symbol of every named
type and method, the interfaces (and interface methods) it implements as
``is_implementation`` relationships: a type whose method set (pointer
receivers, promoted methods and embedded interfaces included, as the Go
type checker reads them) has every method of the interface. Each recorded
relationship whose two ends are declarations of the analyzed files is one
link: a concrete type IMPLEMENTS an interface, and an interface method
DISPATCHES_TO the method a call through it can run. An interface or method
declared outside the repository (``io.Reader``, ``error``) has no
declaration to link to.

The method-set rule of
``deepthought.analysis.adapters.languages.go.interfaces`` stands where scip-go
records nothing it could: for types of files no scip-go index covers, for
interfaces declared inside a function (scip-go takes only package-level types),
for a type and an interface indexed by separate scip-go runs (the pass over
directories ``./...`` skips, such as testdata), and, for scip-go 0.2.7, where
the type and the interface are in different packages and either package has
in-package tests: scip-go then reads that package's declarations from its test
variant, whose named types are not the ones the other package's signatures
name, and records no implementation (see ``method_set_stands``).
"""

from dataclasses import dataclass, field
import posixpath
import re

from .calls import ScipReferences, _declaration, _key

SCIP_GO_IMPLEMENTATION = "scip.go-implementation"
SCIP_TYPESCRIPT_IMPLEMENTATION = "scip.typescript-implementation"
SCIP_PYTHON_IMPLEMENTATION = "scip.python-implementation"
_TYPESCRIPT = {"typescript", "javascript"}
_PYTHON = {"python"}

_CONCRETE = {"Struct", "Type"}


@dataclass(frozen=True)
class ScipImplementations:
    # (type id, interface id), sorted.
    implements: tuple[tuple[str, str], ...]
    # (interface method id, method id), sorted.
    dispatches: tuple[tuple[str, str], ...]
    # Parsed Go files a scip-go index covers: the method-set rule does not
    # run for their types.
    covered: frozenset[str]
    # (indexer name@version, receipt digest) per pair of either kind.
    producers: dict
    # Directories of covered Go packages with in-package test files.
    tested: frozenset[str] = frozenset()
    # Receipt digest of the scip-go index covering each covered file.
    runs: dict = field(default_factory=dict)
    # (base or interface method id, overriding or implementing method id),
    # sorted: TypeScript and JavaScript, from scip-typescript.
    typescript_dispatches: tuple[tuple[str, str], ...] = ()
    # The same for Python, from scip-python.
    python_dispatches: tuple[tuple[str, str], ...] = ()

    def method_set_stands(self, type_, interface) -> bool:
        """Whether the method-set rule's (type, interface) pair stands:
        scip-go could not record it (see the module docstring)."""
        if type_.file not in self.covered:
            return True
        if "." in interface.symbol:
            return True  # Declared inside a function.
        if self.runs.get(type_.file) != self.runs.get(interface.file):
            return True  # Indexed by separate scip-go runs, which see neither.
        directories = {posixpath.dirname(f) for f in (type_.file, interface.file)}
        return len(directories) == 2 and bool(directories & self.tested)


def bind_implementations(result, references: ScipReferences) -> ScipImplementations:
    """The links scip-go records between declarations of ``result``.
    ``references`` is a
    ``deepthought.analysis.tools.scip.calls.ScipReferences`` over the
    run's indexes."""
    languages = {item.file: item.language for item in result.coverage}
    views = {}
    covered = set()
    for file, view in references.covering.items():
        if view.tool.startswith("scip-go@") and languages.get(file) == "go":
            covered.add(file)
            # Indexes of one indexer share their definitions.
            views[id(view.definitions)] = view
    interface_methods = _interface_methods(result.definitions)
    implements, dispatches, producers = set(), set(), {}
    for view in views.values():
        for found in view.definitions.values():
            for scip in found:
                if not scip.implements or scip.file not in covered:
                    continue
                source = _declaration(scip, view, references.lines, references.in_file)
                if source is None:
                    continue
                for native in scip.implements:
                    for target_scip in view.definitions.get(
                        _key(scip.file, native), ()
                    ):
                        target = _declaration(
                            target_scip, view, references.lines, references.in_file
                        )
                        if target is None or target.id == source.id:
                            continue
                        if source.kind in _CONCRETE and target.kind == "Interface":
                            pair = (source.id, target.id)
                            implements.add(pair)
                        elif (
                            source.kind == "Method"
                            and source.id not in interface_methods
                            and target.id in interface_methods
                        ):
                            pair = (target.id, source.id)
                            dispatches.add(pair)
                        else:
                            continue
                        producers[pair] = (view.tool, view.receipt)
    typescript = _class_dispatches(
        references, languages, producers, "scip-typescript@", _TYPESCRIPT
    )
    python = _class_dispatches(
        references, languages, producers, "scip-python@", _PYTHON
    )
    return ScipImplementations(
        tuple(sorted(implements)),
        tuple(sorted(dispatches)),
        frozenset(covered),
        producers,
        _tested(covered, references.lines),
        {file: references.covering[file].receipt for file in covered},
        typescript,
        python,
    )


def _class_dispatches(references, languages, producers, tool, wanted):
    """(base method, method) pairs the indexer ``tool`` (scip-typescript,
    scip-python) records between methods of the analyzed files of the
    ``wanted`` languages: a class method that overrides a method of a class
    it extends, or implements a method of an interface (or abstract base) it
    implements. A call the type checker binds to the base or interface
    method can run the other."""
    views = {}
    for file, view in references.covering.items():
        if view.tool.startswith(tool) and languages.get(file) in wanted:
            views[id(view.definitions)] = view
    pairs = set()
    for view in views.values():
        for found in view.definitions.values():
            for scip in found:
                if not scip.implements or languages.get(scip.file) not in wanted:
                    continue
                source = _declaration(scip, view, references.lines, references.in_file)
                if source is None or source.kind != "Method":
                    continue
                for native in scip.implements:
                    for target_scip in view.definitions.get(
                        _key(scip.file, native), ()
                    ):
                        target = _declaration(
                            target_scip, view, references.lines, references.in_file
                        )
                        if (
                            target is None
                            or target.id == source.id
                            or target.kind != "Method"
                        ):
                            continue
                        pair = (target.id, source.id)
                        pairs.add(pair)
                        producers[pair] = (view.tool, view.receipt)
    return tuple(sorted(pairs))


_PACKAGE = re.compile(rb"^package\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)


def _package(lines, file):
    """The package clause's name of a Go file, or None."""
    text = b"\n".join(lines.get(file, n) for n in range(1, 200))
    found = _PACKAGE.search(text)
    return found and found.group(1)


def _tested(covered, lines):
    """Directories of ``covered`` holding a _test.go file of the package
    itself (not an external ``_test`` package)."""
    packages = {}
    for file in sorted(covered):
        if not file.endswith("_test.go"):
            packages.setdefault(posixpath.dirname(file), _package(lines, file))
    return frozenset(
        posixpath.dirname(file)
        for file in covered
        if file.endswith("_test.go")
        and _package(lines, file) is not None
        and _package(lines, file) == packages.get(posixpath.dirname(file))
    )


def _interface_methods(definitions):
    """Ids of the methods declared inside a Go interface's span."""
    spans = {}
    for d in definitions:
        if d.kind == "Interface":
            spans.setdefault(d.file, []).append(d)
    return {
        d.id
        for d in definitions
        if d.kind == "Method"
        and any(
            (i.line, i.column) <= (d.line, d.column)
            and (d.end_line, d.end_column) <= (i.end_line, i.end_column)
            for i in spans.get(d.file, ())
        )
    }
