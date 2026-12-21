"""Local full-snapshot extraction, independent of storage and host platforms."""

from hashlib import sha256
from importlib.metadata import version
import json
import os
import pickle
import posixpath
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
from threading import Event

from dataclasses import dataclass

from deepthought.common.path_patterns import matches_any
from deepthought.common.walk import kept_directories
from deepthought.common.repo_files import (
    LINK_OUTSIDE,
    LinkOutsideRepository,
    open_repository_file,
)
from deepthought.core.models import (
    AnalysisResult,
    CallSite,
    Definition,
    Diagnostic,
    FileCoverage,
    ImplBlock,
    Import,
    PackageClause,
    Supertype,
    is_relative_file,
)
from ..tools.tree_sitter.syntax import (
    DEFAULT_LANGUAGES,
    LANGUAGES,
    extract,
    extract_c,
    extract_c_call_sites,
    extract_cpp,
    extract_csharp,
    extract_php,
    extract_ruby,
    extract_call_sites,
    extract_cargo_manifest,
    extract_go_module,
    extract_package_entries,
    extract_script_config,
    extract_impls,
    extract_imports,
    extract_packages,
    extract_supertypes,
    make_parser,
    read_source,
    rust_macro_rules,
    script_source,
    sources_of_declarations,
    RustExpander,
)
from ..adapters.frameworks.svelte import sfc as svelte_sfc
from ..adapters.frameworks.vue import sfc as vue_sfc
from deepthought._version import __version__

# Diagnostics a parsed file can produce; any other diagnostic for a recorded
# file means the file was not fully parsed, so its facts are not reused.
_PARSE_DIAGNOSTICS = {"syntax_error"}
# The last analysis of this process, by (resolved root, repository id).
# Several tools of one index read the same tree (tree-sitter, then the
# service and data contracts); each later read reuses the facts of files
# whose bytes did not change (reusable_files) instead of parsing them again.
_LAST_ANALYSIS = {}
# The declarations' sources the last analysis that asked for them read, by
# (resolved root, repository id): {file: ((digest, language, item macros),
# sources, signature spans)}. A later analysis that reuses a file's facts
# reuses them while those three are the same (all the sources depend on;
# the spans carry the definitions they were found for).
_LAST_SOURCES = {}
# Called, then forgotten, once the next analysis is kept in _LAST_ANALYSIS:
# a caller can start work that reuses it (a forked tool) while the analysing
# tool goes on.
AFTER_ANALYSIS = []
_SCRIPT_MANIFESTS = frozenset({"tsconfig.json", "jsconfig.json", "package.json"})
# Analyses are kept on disk between runs (``_keep_analysis``) unless this is
# "0", the same switch and byte budget as for kept tool outputs.
KEEP_ANALYSES_VARIABLE = "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS"
# A whole repository by default: a large monorepo can hold tens of
# thousands of source files.
DEFAULT_MAX_FILES = 250_000
DEFAULT_MAX_TOTAL_BYTES = 1_000_000_000
# Bumped when the parser reads more from a file than earlier facts hold
# (2: what a catch handler does, Go error checks included; 3: function
# literals named by where they are written; 4: TypeScript constructor
# parameter properties as fields; 5: where a field store's value comes
# from; 6: records copied member by member), so a warm re-index parses
# again.
FACTS_REVISION = "6"
# Fact kinds this engine records; part of snapshot identity, and an earlier
# analysis is reused only if it recorded all of them.
CAPABILITIES = (
    "call_sites",
    "definitions",
    "impls",
    "imports",
    "packages",
    "supertypes",
)


@dataclass(frozen=True)
class _FileFacts:
    coverage: FileCoverage
    diagnostics: tuple[Diagnostic, ...]
    definitions: tuple[Definition, ...]
    call_sites: tuple[CallSite, ...]
    imports: tuple[Import, ...]
    supertypes: tuple[Supertype, ...]
    packages: tuple[PackageClause, ...]
    impls: tuple[ImplBlock, ...]
    versions: dict

    def matches(self, language, digest, versions):
        """Same bytes, language and grammar packages as the recorded parse."""
        return (
            self.coverage.language == language
            and self.coverage.digest == digest
            and all(
                versions.get(name) == value for name, value in self.versions.items()
            )
        )


# The analyzer input naming the Rust macros whose invocations are read as the
# items they are given (see syntax.RustExpander), comma-separated.
RUST_ITEM_MACROS = "rust-item-macros"


def _rust_item_macros(root, include, exclude, max_file_bytes):
    """Names of the macros every ``macro_rules!`` definition of which, in the
    selected Rust sources, passes items through unchanged."""
    found = {}
    parser = None
    for directory, dirs, names, directory_fd in os.fwalk(root, follow_symlinks=False):
        dirs[:] = kept_directories(directory, dirs)
        for name in sorted(names):
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if (
                not name.endswith(".rs")
                or not matches_any(relative, include)
                or matches_any(relative, exclude)
            ):
                continue
            try:
                fd = open_repository_file(
                    root, relative, name=name, directory_fd=directory_fd
                )
                with os.fdopen(fd, "rb") as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                        continue
                    content = source.read(max_file_bytes + 1)
            except OSError:
                continue
            if len(content) > max_file_bytes or b"macro_rules" not in content:
                continue
            parser = parser or make_parser("rust", ".rs")
            for macro, through in rust_macro_rules(parser.parse(content), content):
                found.setdefault(macro, set()).add(through)
    return ",".join(sorted(name for name, kinds in found.items() if kinds == {True}))


def reusable_files(previous, repository_id):
    """Per-file facts of ``previous`` that may stand in for parsing a file.

    Facts are reused only from a schema 3 tree-sitter analysis of the same
    repository identity by this engine version (identities include both), and
    only for files that were fully parsed. Returns (facts by file, reason the
    whole analysis was rejected or None).
    """
    if previous is None:
        return {}, None
    if not isinstance(previous, AnalysisResult):
        raise ValueError("previous must be an AnalysisResult")
    recorded = dict(previous.analyzer_versions)
    if previous.analyzer != "tree-sitter" or previous.schema_version != "3":
        return {}, "not_a_tree_sitter_schema_3_analysis"
    if previous.repository_id != repository_id:
        return {}, "different_repository_id"
    if recorded.get("deepthought-analysis-engine") != __version__:
        return {}, "different_engine_version"
    if recorded.get("deepthought-facts") != FACTS_REVISION:
        return {}, "different_facts_revision"
    if previous.coordinate_encoding != "utf-8":
        return {}, "different_coordinate_encoding"
    if not set(CAPABILITIES) <= set(previous.capabilities):
        return {}, "missing_fact_kinds"
    grouped = {}
    for kind, items in (
        ("diagnostics", previous.diagnostics),
        ("definitions", previous.definitions),
        ("call_sites", previous.call_sites),
        ("imports", previous.imports),
        ("supertypes", previous.supertypes),
        ("packages", previous.packages),
        ("impls", previous.impls),
    ):
        for item in items:
            grouped.setdefault(item.file, {}).setdefault(kind, []).append(item)
    facts = {}
    for item in previous.coverage:
        own = grouped.get(item.file, {})
        diagnostics = tuple(own.get("diagnostics", ()))
        if item.status not in {"analyzed", "partial"} or item.digest is None:
            continue
        if any(d.code not in _PARSE_DIAGNOSTICS for d in diagnostics):
            continue
        language = LANGUAGES.get(item.language)
        if language is None:
            continue
        packages = ("tree-sitter", language[1].replace("_", "-"))
        if posixpath.basename(item.file) in _SCRIPT_MANIFESTS:
            packages = ()
        if item.language == "rust":
            # Rust facts depend on which macros pass items through.
            packages += (RUST_ITEM_MACROS,)
        if any(name not in recorded for name in packages):
            continue
        facts[item.file] = _FileFacts(
            item,
            diagnostics,
            tuple(own.get("definitions", ())),
            tuple(own.get("call_sites", ())),
            tuple(own.get("imports", ())),
            tuple(own.get("supertypes", ())),
            tuple(own.get("packages", ())),
            tuple(own.get("impls", ())),
            {name: recorded[name] for name in packages},
        )
    return facts, None


# The component formats read through their framework's own parser: suffix
# -> (reading module, the parser package and its pinned version).
_COMPONENTS = {
    vue_sfc.SUFFIX: (
        vue_sfc,
        "@vue/compiler-sfc",
        vue_sfc.VUE_COMPILER_SFC_VERSION,
    ),
    svelte_sfc.SUFFIX: (svelte_sfc, "svelte", svelte_sfc.SVELTE_VERSION),
}


def _components_under(root, suffix):
    """Every component with ``suffix`` under ``root`` that the walk may
    read."""
    found = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = kept_directories(directory, dirs)
        for name in names:
            if name.endswith(suffix):
                found.append((Path(directory) / name).relative_to(root).as_posix())
    return sorted(found)


def _source_language(name, languages):
    """The language of ``languages`` whose source suffix ``name`` has, or
    None."""
    suffix = Path(name).suffix
    if suffix == ".h" and "cpp" in languages:
        # A header is read as C++ when C++ is selected: C++ code includes
        # it, and the C++ grammar reads C declarations too.
        return "cpp"
    return next((lang for lang in languages if suffix in LANGUAGES[lang][0]), None)


def source_languages(root, include=("*",), exclude=()):
    """{language: number of source files} of a workspace, for every language
    the engine reads: the files ``analyze_repository`` with all languages
    would select by their suffix (manifests left out)."""
    root = Path(root)
    languages = tuple(sorted(LANGUAGES))
    counts = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = kept_directories(directory, dirs)
        for name in names:
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if not matches_any(relative, include) or matches_any(relative, exclude):
                continue
            language = _source_language(name, languages)
            if language is not None:
                counts[language] = counts.get(language, 0) + 1
    return counts


# Fewer files than this are read in the walk's own process.
_SERIAL_FILES = 64
_PARSE_WORKERS_VARIABLE = "DEEPTHOUGHT_PARSE_WORKERS"


class _Read:
    """The facts a parse found in one file, in the order it found them."""

    __slots__ = (
        "coverage",
        "diagnostics",
        "definitions",
        "imports",
        "call_sites",
        "supertypes",
        "packages",
        "impls",
        # (file, (digest, language, item macros), its declaration_sources,
        # its signature spans) when the job asked for them.
        "sources",
    )

    def __init__(self):
        for name in self.__slots__:
            setattr(self, name, [])


# This process's parsers, by (language, suffix).
_PARSERS = {}


def _parser(language, suffix):
    key = (language, suffix)
    if key not in _PARSERS:
        _PARSERS[key] = make_parser(language, suffix)
    return _PARSERS[key]


def _read_file(job):
    """Parse one file and extract its facts: ``job`` is (language, suffix,
    content, repository_id, relative, digest, item_macros, sources). An
    error the file causes is recorded as its coverage and diagnostic, as
    the walk records one. With ``sources``, a source file read in full or
    in part also gets its declarations' sources (syntax.declaration_sources)
    from the same tree."""
    *facts, wanted = job
    nodes = {} if wanted else None
    trees = []
    # What each function's locals hold (syntax._value_sources), shared by
    # call-site extraction and the declarations' sources of the same tree
    # (keyed by node id, so not for Rust, whose item macros add trees).
    held = {} if facts[0] != "rust" else None
    found = _read_facts(tuple(facts), nodes, trees, held)
    language, relative = facts[0], facts[4]
    if (
        nodes is not None
        and found.coverage
        and found.coverage[0].status in {"analyzed", "partial"}
        and Path(relative).suffix in LANGUAGES.get(language, ((),))[0]
    ):
        try:
            found.sources.append(
                (
                    relative,
                    (facts[5], language, tuple(facts[6])),
                    sources_of_declarations(nodes, facts[2], held=held),
                    _signatures(trees, language, relative, found.definitions),
                )
            )
        except Exception:
            # Left for the caller to read again, as it would without these.
            pass
    return found


def read_source_file(root, relative, *, repository_id, languages=None):
    """One source file's declarations as ``analyze_repository`` reads them:
    ``(digest, definitions, {definition id: its declaration_sources})``, or
    None when ``relative`` is no source file of ``languages`` (every
    language by default) or cannot be read. The same parse and extraction
    run as in a full analysis, so ids and text digests equal the index's;
    what needs other files (calls, imports resolved) is not read."""
    languages = tuple(sorted(LANGUAGES)) if languages is None else tuple(languages)
    language = _source_language(PurePosixPath(relative).name, languages)
    if language is None:
        return None
    try:
        fd = open_repository_file(Path(root), relative)
        with os.fdopen(fd, "rb") as source:
            content = source.read()
        content.decode("utf-8")
    except (OSError, UnicodeError, LinkOutsideRepository):
        return None
    digest = sha256(content).hexdigest()
    suffix, script = script_source(relative, content)
    found = _read_file(
        (language, suffix, script, repository_id, relative, digest, (), True)
    )
    if not found.coverage or found.coverage[0].status not in {"analyzed", "partial"}:
        return None
    sources = {}
    for _, _, declared, _ in found.sources:
        sources.update(declared)
    return digest, list(found.definitions), sources


def _signatures(trees, language, relative, definitions):
    """(signature_key, signature_spans) of a file's definitions from its
    tree, or None where signature_types reads the file another way."""
    from ..tools.scip import signature_types

    if not trees or signature_types._language(relative) != language:
        return None
    wanted = signature_types.wanted_signatures(definitions)
    return (
        signature_types.signature_key(wanted),
        signature_types.spans_in_tree(trees[0].root_node, wanted),
    )


def _read_facts(job, nodes, trees=None, held=None):
    language, suffix, content, repository_id, relative, digest, item_macros = job
    found = _Read()
    try:
        tree, blank = read_source(_parser(language, suffix), language, suffix, content)
        if trees is not None:
            trees.append(tree)
        if tree.root_node.has_error or blank:
            found.coverage.append(FileCoverage(relative, language, "partial", digest))
            found.diagnostics.append(
                Diagnostic(
                    "syntax_error",
                    "Source contains syntax errors"
                    + (
                        "; lines "
                        + ", ".join(str(row + 1) for row in blank)
                        + " the grammar cannot read were read as blank "
                        "so the declarations after them are kept"
                        if blank
                        else ""
                    ),
                    relative,
                )
            )
        else:
            found.coverage.append(FileCoverage(relative, language, "analyzed", digest))
        if language == "c":
            # C: declarations, includes and calls.
            declared = extract_c(tree, content, repository_id, relative, nodes=nodes)
            found.definitions.extend(declared)
            found.imports.extend(
                extract_imports(tree, content, repository_id, relative, "c")
            )
            found.call_sites.extend(
                extract_c_call_sites(tree, content, repository_id, relative, declared)
            )
            return found
        if language == "cpp":
            # C++: declarations only so far.
            found.definitions.extend(
                extract_cpp(tree, content, repository_id, relative, nodes=nodes)
            )
            return found
        if language == "ruby":
            # Ruby: declarations only so far.
            found.definitions.extend(
                extract_ruby(tree, content, repository_id, relative, nodes=nodes)
            )
            return found
        if language == "csharp":
            # C#: declarations only so far.
            found.definitions.extend(
                extract_csharp(tree, content, repository_id, relative, nodes=nodes)
            )
            return found
        if language == "php":
            # PHP: declarations and imports so far.
            found.definitions.extend(
                extract_php(tree, content, repository_id, relative, nodes=nodes)
            )
            found.imports.extend(
                extract_imports(tree, content, repository_id, relative, "php")
            )
            return found
        expander = RustExpander(content, item_macros) if language == "rust" else None
        declared = extract(
            tree, content, repository_id, relative, nodes=nodes, expander=expander
        )
        found.definitions.extend(declared)
        found.imports.extend(
            extract_imports(
                tree,
                content,
                repository_id,
                relative,
                language,
                expander=expander,
            )
        )
        found.call_sites.extend(
            extract_call_sites(
                tree,
                content,
                repository_id,
                relative,
                declared,
                expander=expander,
                held=held,
            )
        )
        if language == "rust":
            # Rust: a trait's supertraits are supertypes; impls are
            # their own facts.
            found.supertypes.extend(
                extract_supertypes(
                    tree,
                    content,
                    repository_id,
                    relative,
                    declared,
                    expander=expander,
                )
            )
            found.impls.extend(
                extract_impls(tree, content, repository_id, relative, expander=expander)
            )
            return found
        found.supertypes.extend(
            extract_supertypes(tree, content, repository_id, relative, declared)
        )
        if language in {"go", "java"}:
            found.packages.extend(
                extract_packages(tree, content, repository_id, relative)
            )
    except ImportError:
        found.coverage.append(FileCoverage(relative, language, "unavailable", digest))
        found.diagnostics.append(
            Diagnostic(
                "grammar_unavailable",
                f"Provision the {language} grammar before analysis",
                relative,
            )
        )
    except (OSError, UnicodeError, ValueError) as exc:
        # The file failed, whatever its parse said before.
        found.coverage = [c for c in found.coverage if c.file != relative]
        found.coverage.append(FileCoverage(relative, language, "failed", digest))
        found.diagnostics.append(Diagnostic("source_unreadable", str(exc), relative))
    return found


class _Pending:
    """A file's place in the walk's fact lists while a worker reads it."""

    __slots__ = ("read",)


class _ParallelReader:
    """Reads files in worker processes, a chunk at a time, while the walk
    goes on.

    A file read by a worker holds its place in every fact list (a
    ``_Pending``) and ``finish`` puts the worker's facts there, so the
    lists come out in walk order, as reading in the walk gives them. The
    first ``_SERIAL_FILES`` files wait: a walk that finds no more reads them
    in its own process and starts no workers. ``$DEEPTHOUGHT_PARSE_WORKERS``
    sets the number of workers (default one per usable CPU); 1 reads every
    file in the walk's own process.

    Workers are plain ``python`` processes fed pickled chunks over a pipe
    (``_serve``), each by a thread of this process: they import only the
    engine, never the caller's main module, and inherit no threads."""

    CHUNK = 16

    def __init__(self, workers, function=_read_file):
        self.workers = workers
        self.function = function
        self.waiting = []
        self.queue = None
        self.threads = []
        self.processes = []
        self.error = None

    @classmethod
    def wanted(cls, function=_read_file):
        try:
            workers = int(os.environ.get(_PARSE_WORKERS_VARIABLE, "0"))
        except ValueError:
            workers = 0
        if workers <= 0:
            workers = (
                len(os.sched_getaffinity(0))
                if hasattr(os, "sched_getaffinity")
                else os.cpu_count() or 1
            )
        return cls(workers, function) if workers > 1 else None

    def put(self, job):
        """Queue a job; its result lands in the returned ``_Pending``."""
        pending = _Pending()
        pending.read = None
        self.waiting.append((job, pending))
        if self.queue is not None or len(self.waiting) >= _SERIAL_FILES:
            while len(self.waiting) >= self.CHUNK:
                self._submit(self.waiting[: self.CHUNK])
                del self.waiting[: self.CHUNK]
        return pending

    def complete(self):
        """Wait until every queued job has its result."""
        if self.queue is None:
            for job, pending in self.waiting:
                pending.read = self.function(job)
        elif self.waiting:
            self._submit(self.waiting)
        self.waiting = []
        self._stop()
        if self.error is not None:
            raise self.error

    def add(self, job, lists):
        pending = self.put(job)
        for name in _Read.__slots__:
            lists[name].append(pending)

    def _start(self):
        import queue
        import threading

        # Bounded, so the walk does not hold every source it has read.
        self.queue = queue.Queue(maxsize=4 * self.workers)
        for _ in range(self.workers):
            process = subprocess.Popen(
                [sys.executable, "-c", _WORKER_PROGRAM],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            pickle.dump(list(sys.path), process.stdin)
            process.stdin.flush()
            self.processes.append(process)
            thread = threading.Thread(target=self._feed, args=(process,), daemon=True)
            thread.start()
            self.threads.append(thread)

    def _feed(self, process):
        while True:
            item = self.queue.get()
            if item is None:
                return
            chunk, places = item
            if self.error is not None:
                continue
            try:
                pickle.dump((self.function, chunk), process.stdin)
                process.stdin.flush()
                status, value = pickle.load(process.stdout)
            except (OSError, EOFError, pickle.UnpicklingError) as exc:
                self.error = RuntimeError(f"A file reader process stopped: {exc}")
                continue
            if status != "ok":
                self.error = RuntimeError("A file reader process failed:\n" + value)
                continue
            for pending, read in zip(places, value):
                pending.read = read

    def _submit(self, chunk):
        if self.queue is None:
            self._start()
        self.queue.put(([job for job, _ in chunk], [pending for _, pending in chunk]))

    def finish(self, lists):
        self.complete()
        for name, items in lists.items():
            items[:] = [
                part
                for item in items
                for part in (
                    getattr(item.read, name) if type(item) is _Pending else (item,)
                )
            ]

    def _stop(self):
        for _ in self.threads:
            self.queue.put(None)
        for thread in self.threads:
            thread.join()
        self.threads = []
        for process in self.processes:
            process.stdin.close()
            process.wait()
        self.processes = []

    def close(self):
        """Stop the workers at once (the walk failed or finished)."""
        for process in self.processes:
            process.kill()
        if self.threads:
            self.error = self.error or RuntimeError("stopped")
            while True:
                try:
                    self.queue.get_nowait()
                except Exception:
                    break
            for _ in self.threads:
                self.queue.put(None)
            for thread in self.threads:
                thread.join()
            self.threads = []
        for process in self.processes:
            process.wait()
        self.processes = []


def map_in_workers(function, jobs):
    """``[function(job) for job in jobs]``, in order, computed by the file
    reader workers (see ``_ParallelReader``) when there are enough jobs.

    ``function`` must be a module-level function, and jobs and results must
    pickle."""
    reader = _ParallelReader.wanted(function)
    if reader is None:
        return [function(job) for job in jobs]
    try:
        places = [reader.put(job) for job in jobs]
        reader.complete()
        return [pending.read for pending in places]
    finally:
        reader.close()


# A file reader worker: takes this process's import path, then serves.
_WORKER_PROGRAM = (
    "import pickle, sys\n"
    "sys.path[:0] = pickle.load(sys.stdin.buffer)\n"
    "from deepthought.analysis.engine.orchestrator import _serve\n"
    "_serve()\n"
)


def _serve():
    """Read chunks of jobs from stdin and answer each with its reads."""
    import traceback

    source = sys.stdin.buffer
    # Answers go to the pipe only: anything printed goes to stderr.
    answers = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    while True:
        try:
            function, jobs = pickle.load(source)
        except EOFError:
            return
        try:
            answer = ("ok", [function(job) for job in jobs])
        except Exception:
            answer = ("error", traceback.format_exc())
        pickle.dump(answer, answers)
        answers.flush()


def analyze_repository(
    path: str | Path,
    *,
    repository_id: str,
    languages: tuple[str, ...] = DEFAULT_LANGUAGES,
    max_file_bytes: int = 2_000_000,
    cancel_event: Event | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    include: tuple[str, ...] = ("*",),
    exclude: tuple[str, ...] = (),
    previous: AnalysisResult | None = None,
    reuse: dict | None = None,
    sources: dict | None = None,
    signatures: dict | None = None,
    announce: bool = True,
) -> AnalysisResult:
    """Extract named declarations; cancellation is cooperative between files.

    With ``previous``, a file whose bytes equal a file that analysis recorded
    keeps that analysis's facts instead of being parsed again. Every file is
    still read and checked against the limits, so the result equals a full run
    (see reusable_files). ``reuse``, when given, receives the counts of reused
    and parsed files and why ``previous`` was rejected, if it was.
    ``sources``, when given, receives {file: its declarations' sources
    (syntax.declaration_sources)} for each source file this run parsed,
    read from the same tree as its facts; files whose facts were reused
    are not in it. With ``sources``, ``signatures`` (when given) receives
    {file: (signature_key, spans)} (signature_types.signature_spans) the
    same way. ``announce=False`` leaves the AFTER_ANALYSIS callbacks
    for the caller to run (announce_analysis) once it has added what later
    tools reuse too.
    """
    root = Path(path).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Workspace must be a directory")
    if not repository_id.strip():
        raise ValueError("repository_id must be nonempty")
    if not languages or set(languages) - LANGUAGES.keys():
        raise ValueError(
            "Supported languages: c, cpp, go, java, javascript, php, python, ruby, "
            "rust, typescript"
        )
    if max_file_bytes < 1:
        raise ValueError("max_file_bytes must be positive")
    if max_files < 1 or max_total_bytes < 1:
        raise ValueError("File and total-byte limits must be positive")
    languages = tuple(sorted(set(languages)))
    definitions, imports, coverage, diagnostics = [], [], [], []
    call_sites = []
    supertypes = []
    packages = []
    impls = []
    declared_sources = []
    lists = {
        "coverage": coverage,
        "diagnostics": diagnostics,
        "definitions": definitions,
        "imports": imports,
        "call_sites": call_sites,
        "supertypes": supertypes,
        "packages": packages,
        "impls": impls,
        "sources": declared_sources,
    }
    reader = _ParallelReader.wanted()
    parsers, versions = (
        {},
        {
            "deepthought-analysis-engine": __version__,
            "deepthought-facts": FACTS_REVISION,
        },
    )
    components_read = set()
    if "rust" in languages:
        try:
            versions[RUST_ITEM_MACROS] = _rust_item_macros(
                root, include, exclude, max_file_bytes
            )
        except ImportError:
            pass  # The grammar is missing: each Rust file reports it.
    item_macros = [m for m in versions.get(RUST_ITEM_MACROS, "").split(",") if m]
    # Facts name files by their path in the tree, so a copy of the tree
    # elsewhere reuses them too.
    kept_as = (
        repository_id,
        languages,
        tuple(include),
        tuple(exclude),
        max_file_bytes,
        max_files,
        max_total_bytes,
    )
    if previous is None:
        # Another tool of this run read the same tree: its facts stand in
        # for files whose bytes are unchanged, as an explicit previous does.
        previous = _LAST_ANALYSIS.get((root, repository_id))
    known_sources = _LAST_SOURCES.get((root, repository_id))
    if previous is None:
        # Else the same analysis an earlier run of the same engine code
        # kept, with the declarations' sources it read.
        previous, kept_sources = _kept_analysis(kept_as)
        if known_sources is None:
            known_sources = kept_sources
    reusable, rejected = reusable_files(previous, repository_id)
    known_sources = known_sources or {}
    stats = {"reused": 0, "parsed": 0, "previous_rejected": rejected}
    cancelled = False
    stop = False
    processed = total_bytes = 0

    def directory_error(exc):
        diagnostics.append(
            Diagnostic(
                "directory_unreadable", "Could not enumerate a selected directory"
            )
        )

    try:
        for directory, dirs, names, directory_fd in os.fwalk(
            root, follow_symlinks=False, onerror=directory_error
        ):
            if stop:
                break
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            dirs[:] = kept_directories(directory, dirs)
            for name in sorted(names):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                relative = (Path(directory) / name).relative_to(root).as_posix()
                if not matches_any(relative, include) or matches_any(relative, exclude):
                    continue
                suffix = Path(name).suffix
                language = _source_language(name, languages)
                if name == "go.mod" and "go" in languages:
                    # Go module files declare the import path prefix of their tree.
                    language = "go"
                if name == "Cargo.toml" and "rust" in languages:
                    # Cargo manifests declare the crates of their package.
                    language = "rust"
                script = next(
                    (
                        lang
                        for lang in (
                            ("typescript", "javascript")
                            if name == "tsconfig.json"
                            else ("javascript", "typescript")
                        )
                        if lang in languages
                    ),
                    None,
                )
                if name in _SCRIPT_MANIFESTS and script is not None:
                    # TypeScript and jsconfig projects map bare specifiers by
                    # their paths, and package.json names a directory's entry.
                    language = script
                if language is None:
                    continue
                if not is_relative_file(relative):
                    diagnostics.append(
                        Diagnostic(
                            "invalid_source_path",
                            "Selected source path cannot be represented in a portable artifact",
                        )
                    )
                    continue
                if processed >= max_files:
                    diagnostics.append(
                        Diagnostic(
                            "file_count_limit", "Analysis reached max_files", relative
                        )
                    )
                    stop = True
                    break
                processed += 1
                digest = None
                try:
                    try:
                        fd = open_repository_file(
                            root, relative, name=name, directory_fd=directory_fd
                        )
                    except LinkOutsideRepository as exc:
                        # Not this repository's source: noted, not counted
                        # against the run (grammar_gaps.settled).
                        processed -= 1
                        diagnostics.append(
                            Diagnostic(LINK_OUTSIDE, exc.strerror, relative)
                        )
                        continue
                    with os.fdopen(fd, "rb") as source:
                        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                            raise ValueError("Source must be a regular file")
                        content = source.read(
                            min(max_file_bytes + 1, max_total_bytes - total_bytes + 1)
                        )
                    digest = sha256(content).hexdigest()
                    total_bytes += len(content)
                    if total_bytes > max_total_bytes:
                        diagnostics.append(
                            Diagnostic(
                                "total_byte_limit",
                                "Analysis reached max_total_bytes",
                                relative,
                            )
                        )
                        coverage.append(FileCoverage(relative, language, "skipped"))
                        stop = True
                        break
                    if len(content) > max_file_bytes:
                        coverage.append(FileCoverage(relative, language, "skipped"))
                        diagnostics.append(
                            Diagnostic(
                                "file_limit", "Source exceeds max_file_bytes", relative
                            )
                        )
                        continue
                    content.decode("utf-8")
                    if name == "go.mod":
                        module = extract_go_module(content, repository_id, relative)
                        coverage.append(
                            FileCoverage(
                                relative,
                                language,
                                "analyzed" if module else "partial",
                                digest,
                            )
                        )
                        if not module:
                            diagnostics.append(
                                Diagnostic(
                                    "syntax_error",
                                    "go.mod declares no module path",
                                    relative,
                                )
                            )
                        packages.extend(module)
                        continue
                    if name == "Cargo.toml":
                        crates = extract_cargo_manifest(
                            content, repository_id, relative
                        )
                        coverage.append(
                            FileCoverage(
                                relative,
                                language,
                                "analyzed" if crates is not None else "partial",
                                digest,
                            )
                        )
                        if crates is None:
                            diagnostics.append(
                                Diagnostic(
                                    "syntax_error",
                                    "Cargo.toml is not valid TOML",
                                    relative,
                                )
                            )
                        imports.extend(crates or ())
                        continue
                    if name in _SCRIPT_MANIFESTS and language == script:
                        read_manifest = (
                            extract_package_entries
                            if name == "package.json"
                            else extract_script_config
                        )
                        previous_facts = reusable.get(relative)
                        if (
                            previous_facts is not None
                            and previous_facts.coverage.language == language
                            and previous_facts.coverage.digest == digest
                        ):
                            # Reading a manifest depends on no grammar package.
                            stats["reused"] += 1
                            coverage.append(previous_facts.coverage)
                            diagnostics.extend(previous_facts.diagnostics)
                            imports.extend(previous_facts.imports)
                            continue
                        stats["parsed"] += 1
                        facts, readable = read_manifest(
                            content, repository_id, relative
                        )
                        coverage.append(
                            FileCoverage(
                                relative,
                                language,
                                "analyzed" if readable else "partial",
                                digest,
                            )
                        )
                        if not readable:
                            diagnostics.append(
                                Diagnostic(
                                    "syntax_error",
                                    f"{name} is not valid JSON",
                                    relative,
                                )
                            )
                        imports.extend(facts)
                        continue
                    if suffix in _COMPONENTS and suffix not in components_read:
                        # The framework's parser reads every component in one run.
                        components_read.add(suffix)
                        components, package, pinned = _COMPONENTS[suffix]
                        versions[package] = pinned
                        components.prefetch(root, _components_under(root, suffix))
                    # A component is read as its script blocks: the tree
                    # and every fact below read that source.
                    suffix, content = script_source(relative, content)
                    key = (language, suffix)
                    if key not in parsers:
                        parsers[key] = make_parser(language, suffix)
                        for package in (
                            "tree-sitter",
                            LANGUAGES[language][1].replace("_", "-"),
                        ):
                            versions[package] = version(package)
                    facts = reusable.get(relative)
                    if facts is not None and facts.matches(language, digest, versions):
                        stats["reused"] += 1
                        coverage.append(facts.coverage)
                        diagnostics.extend(facts.diagnostics)
                        definitions.extend(facts.definitions)
                        call_sites.extend(facts.call_sites)
                        imports.extend(facts.imports)
                        supertypes.extend(facts.supertypes)
                        packages.extend(facts.packages)
                        impls.extend(facts.impls)
                        kept = None if sources is None else known_sources.get(relative)
                        if kept is not None and kept[0] == (
                            digest,
                            language,
                            tuple(item_macros),
                        ):
                            declared_sources.append((relative, *kept))
                        continue
                    stats["parsed"] += 1
                    job = (
                        language,
                        suffix,
                        content,
                        repository_id,
                        relative,
                        digest,
                        item_macros,
                        sources is not None,
                    )
                    if reader is None:
                        read = _read_file(job)
                        for name in _Read.__slots__:
                            lists[name].extend(getattr(read, name))
                    else:
                        reader.add(job, lists)
                except ImportError:
                    coverage.append(
                        FileCoverage(relative, language, "unavailable", digest)
                    )
                    diagnostics.append(
                        Diagnostic(
                            "grammar_unavailable",
                            f"Provision the {language} grammar before analysis",
                            relative,
                        )
                    )
                except (OSError, UnicodeError, ValueError) as exc:
                    coverage.append(FileCoverage(relative, language, "failed", digest))
                    diagnostics.append(
                        Diagnostic("source_unreadable", str(exc), relative)
                    )
        if reader is not None:
            reader.finish(lists)
    finally:
        if reader is not None:
            reader.close()
    cancelled = cancelled or (cancel_event is not None and cancel_event.is_set())
    if sources is not None:
        sources.update((file, found) for file, _, found, _ in declared_sources)
        if signatures is not None:
            signatures.update(
                (file, spans)
                for file, _, _, spans in declared_sources
                if spans is not None
            )
        if not cancelled:
            _LAST_SOURCES.clear()
            _LAST_SOURCES[(root, repository_id)] = {
                file: (key, found, spans)
                for file, key, found, spans in declared_sources
            }
    status = (
        "cancelled"
        if cancelled
        else (
            "succeeded" if not diagnostics else ("partial" if definitions else "failed")
        )
    )
    manifest = {
        "repository_id": repository_id,
        "status": status,
        "diagnostics": [vars(item) for item in diagnostics],
        "files": [vars(item) for item in coverage],
        "languages": languages,
        "versions": sorted(versions.items()),
        "analyzer_version": __version__,
        "capabilities": CAPABILITIES,
        "max_file_bytes": max_file_bytes,
        "max_files": max_files,
        "max_total_bytes": max_total_bytes,
        "include": include,
        "exclude": exclude,
    }
    snapshot = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    if reuse is not None:
        reuse.update(stats)
    result = AnalysisResult(
        repository_id,
        snapshot,
        status,
        tuple(definitions),
        tuple(coverage),
        tuple(diagnostics),
        "tree-sitter",
        tuple(sorted(versions.items())),
        capabilities=CAPABILITIES,
        schema_version="3",
        imports=tuple(imports),
        call_sites=tuple(call_sites),
        supertypes=tuple(supertypes),
        packages=tuple(packages),
        impls=tuple(impls),
    )
    if not cancelled:
        _LAST_ANALYSIS.clear()
        _LAST_ANALYSIS[(root, repository_id)] = result
        if stats["parsed"]:
            _keep_analysis(
                kept_as,
                result,
                None if sources is None else _LAST_SOURCES[(root, repository_id)],
            )
        if announce:
            announce_analysis()
    return result


def announce_analysis():
    """Run, then forget, the AFTER_ANALYSIS callbacks: the last analysis is
    ready for later tools to reuse."""
    waiting = AFTER_ANALYSIS[:]
    AFTER_ANALYSIS.clear()
    for call in waiting:
        call()


_SOURCE_DIGEST = []


def source_digest():
    """The digest of every file of this package (its code and data) and of
    the Python running it: the same digest means the same engine code."""
    if not _SOURCE_DIGEST:
        package = Path(__file__).resolve().parents[2]
        digest = sha256(sys.version.encode())
        for path in sorted(package.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                digest.update(path.relative_to(package).as_posix().encode() + b"\0")
                digest.update(sha256(path.read_bytes()).digest())
        _SOURCE_DIGEST.append(digest.hexdigest())
    return _SOURCE_DIGEST[0]


def kept_path(*kept_as):
    """Where something kept between runs under ``kept_as`` (strings) is
    written: beside the kept tool outputs, so that it counts against the
    same byte budget and the least recently used goes first
    (``prune_kept``)."""
    from deepthought.evaluation import _kept_path

    return _kept_path(sha256(json.dumps(list(kept_as)).encode()).hexdigest()) / (
        "output.pickle"
    )


def prune_kept(path):
    """Delete the least recently used kept things past the byte budget,
    after ``path`` (a ``kept_path``) was written."""
    from deepthought.evaluation import _prune_kept

    _prune_kept(path.parent.parent.parent)


def _kept_analysis_path(kept_as):
    """Where the analysis for ``kept_as`` is kept: beside the kept tool
    outputs, so that it counts against the same byte budget and the least
    recently used goes first (``evaluation._prune_kept``)."""
    from deepthought.evaluation import _kept_path

    key = sha256(json.dumps(["analysis", list(kept_as)]).encode()).hexdigest()
    return _kept_path(key) / "output.pickle"


def _kept_analysis(kept_as):
    """(The analysis an earlier run kept with the same arguments, the
    declarations' sources it read or None) when the code that read it is
    still the same, else (None, None). That code is named by what the run
    had run when it kept the analysis (``code_trace.so_far``), so a change
    to code that runs only later (linking rules, the tools after this one)
    keeps it; without such a record, by this whole engine's code.

    It stands in like ``previous``: a file whose bytes are unchanged keeps
    its facts, every other file is parsed, so a run after a small change to
    the code it reads parses only the changed files."""
    if os.environ.get(KEEP_ANALYSES_VARIABLE) == "0":
        return None, None
    path = _kept_analysis_path(kept_as)
    try:
        with path.open("rb") as stream:
            made_by, analysis, sources = pickle.load(stream)
    except Exception:
        return None, None
    if (
        not _same_code(made_by)
        or not isinstance(analysis, AnalysisResult)
        or not isinstance(sources, (dict, type(None)))
    ):
        return None, None
    try:
        os.utime(path)
    except OSError:
        pass
    # Files this run does not read again keep the facts that code read.
    _KEPT_MADE_BY[kept_as] = made_by
    return analysis, sources


# kept_as -> what named the code of the kept analysis this run reused.
_KEPT_MADE_BY = {}


def _code_so_far(kept_as):
    """What names the code that made the analysis kept as ``kept_as`` now:
    the fingerprint of what this process has run so far, with that of the
    kept analysis it reused facts from, when both are complete records;
    else the digest of the whole engine."""
    from . import code_trace

    recorded = code_trace.so_far()
    earlier = _KEPT_MADE_BY.get(kept_as, {"code": None})
    if not recorded.complete or "code" not in earlier:
        return {"source": source_digest()}
    code = code_trace.fingerprint(recorded)
    if earlier["code"] is not None:
        code["functions"] = {**earlier["code"]["functions"], **code["functions"]}
        code["programs"] = {**earlier["code"]["programs"], **code["programs"]}
    return {"code": code}


def _same_code(made_by):
    """Whether the code ``made_by`` (``_code_so_far``) names is unchanged."""
    from . import code_trace

    if not isinstance(made_by, dict):
        return False
    if "code" in made_by:
        return code_trace.unchanged(made_by["code"])
    return made_by.get("source") == source_digest()


def _keep_analysis(kept_as, analysis, sources):
    """Keep ``analysis`` and the declarations' ``sources`` it read (or None)
    for later runs with the same arguments (written to a temporary file and
    renamed into place), within the kept tool outputs' byte budget."""
    if os.environ.get(KEEP_ANALYSES_VARIABLE) == "0":
        return
    path = _kept_analysis_path(kept_as)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
        with temporary.open("wb") as stream:
            pickle.dump((_code_so_far(kept_as), analysis, sources), stream, protocol=5)
        os.replace(temporary, path)
    except OSError:
        return
    from deepthought.evaluation import _prune_kept

    _prune_kept(path.parent.parent.parent)
