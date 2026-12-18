"""JavaScript and TypeScript calls through function values, from the pinned
Jelly call graph.

A call through a value (a callback parameter, a function taken from an
array, a map or an object of plugins, a hook registered and run later) runs
whatever function flows to it. Jelly (``@cs-au-dk/jelly``), a static
analyser for JavaScript and TypeScript, answers that with a points-to
analysis over the program: for each call site, the functions that may be
called there. The engine reads its call graph (``--callgraph-json``) for
the analyzed files and keeps, for each call the parser and the indexes do
not link, the functions Jelly finds that are parsed declarations.

Installed packages are not analyzed (``--ignore-dependencies``): the result
depends on the repository's own files only, whether or not node_modules is
present, so a value that flows only through a dependency's code is not
followed. The tool is pinned (``JELLY_VERSION``) and required where
JavaScript or TypeScript is analyzed: when it is not installed, the engine
installs it into its cache (``tool_provisioning``), and a tool it cannot
have is an error.
"""

from collections import defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from deepthought.common.memory import heavy_program

JELLY_PACKAGE = "@cs-au-dk/jelly"
JELLY_VERSION = "0.13.0"
JELLY_TOOL = f"jelly@{JELLY_VERSION}"
JELLY_ENVIRONMENT_VARIABLE = "DEEPTHOUGHT_JELLY"
JS_CALL_POINTS_TO = "jelly.call-points-to"
# Call resolution reasons that say what a call's name binds: the TypeScript
# compiler finds that the imported name is not exported, so the call runs
# nothing a points-to analysis of the files could add.
DECIDED_REASONS = frozenset({"imported_name_not_declared"})
# Seconds Jelly may analyze before it stops; a stopped analysis is a failure.
JELLY_TIMEOUT = 900
_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
_DECLARATIONS = (".d.ts", ".d.mts", ".d.cts")


# Share of the memory free when Jelly starts that its heap may take; the
# rest covers Node's own memory beside the heap and the processes already
# running (the analysis itself).
JELLY_MEMORY_SHARE = 0.6
_MINIMUM_HEAP_MB = 512


def _available_mb():
    """Megabytes this process can still allocate: the kernel's
    MemAvailable, lowered to the room left under a cgroup v2 memory limit
    (a container's); None where neither is known."""
    found = []
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                found.append(int(line.split()[1]) // 1024)
    except (OSError, ValueError, IndexError):
        pass
    try:
        limit = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        used = Path("/sys/fs/cgroup/memory.current").read_text().strip()
        if limit != "max":
            found.append((int(limit) - int(used)) // 1048576)
    except (OSError, ValueError):
        pass
    return min(found) if found else None


def jelly_environment(environ=None, share=None):
    """The environment Jelly runs in: Node's heap limit set to a share of
    the memory free now, so a project too large for the machine ends Jelly
    with a heap error (a ``jelly_failed`` warning) instead of the system
    killing it or the analysis around it. A heap limit already in
    NODE_OPTIONS is kept; with ``share`` given (a program that runs alone),
    only where it is the larger."""
    environ = dict(os.environ if environ is None else environ)
    options = environ.get("NODE_OPTIONS", "")
    found = _HEAP_FLAG.findall(options)
    if found and share is None:
        return environ
    available = _available_mb()
    if available is None:
        return environ
    heap = max(
        _MINIMUM_HEAP_MB,
        int(available * (JELLY_MEMORY_SHARE if share is None else share)),
    )
    if found and int(found[-1]) >= heap:
        return environ
    options = _HEAP_FLAG.sub("", options).split()
    environ["NODE_OPTIONS"] = " ".join([*options, f"--max-old-space-size={heap}"])
    return environ


def node_heap_mb(environ):
    """The heap limit, in megabytes, of Node run with ``environ``: the one
    NODE_OPTIONS sets, else V8's own for this machine; None when Node
    cannot be asked."""
    found = _HEAP_FLAG.findall(environ.get("NODE_OPTIONS", ""))
    if found:
        return int(found[-1])
    node = shutil.which("node", path=environ.get("PATH"))
    if node is None:
        return None
    if node not in _DEFAULT_HEAPS:
        try:
            completed = subprocess.run(
                [
                    node,
                    "-p",
                    "Math.floor(require('v8').getHeapStatistics()"
                    ".heap_size_limit / 1048576)",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
                env={**environ, "NODE_OPTIONS": ""},
            )
            _DEFAULT_HEAPS[node] = int(completed.stdout.strip())
        except (OSError, subprocess.SubprocessError, ValueError):
            _DEFAULT_HEAPS[node] = None
    return _DEFAULT_HEAPS[node]


_HEAP_FLAG = re.compile(r"--max-old-space-size=(\d+)")
_DEFAULT_HEAPS = {}


def run_node(argv, *, env=None, sized=False, **options):
    """``subprocess.run`` of a Node program that may grow to its heap limit,
    counted as a heavy program (``common.memory.heavy_program``): it starts
    once its heap fits beside the heavy programs running. ``sized``: its
    heap is set to a share of the memory free (``jelly_environment`` of
    ``env``; a number is the share), so it starts once no other heavy
    program runs and is sized then."""
    with heavy_program(None if sized else _need(env), alone=bool(sized)) as declare:
        if sized:
            share = None if sized is True else sized
            env = jelly_environment(env, share)
            declare(_need(env))
        try:
            return subprocess.run(argv, env=env, **options)
        except subprocess.SubprocessError as error:
            heap = node_heap_mb(os.environ if env is None else env)
            if heap is not None:
                error.add_note(f"Node heap limit {heap} MB")
            raise


def _need(env):
    heap = node_heap_mb(os.environ if env is None else env)
    return None if heap is None else heap * 1048576


def _failure(completed, log):
    """Why a Jelly run failed: running out of its heap in one line, else
    what it printed."""
    printed = completed.stderr or log or completed.stdout
    if "heap out of memory" in printed or "Reached heap limit" in printed:
        return "Jelly ran out of memory (its Node heap limit)"
    return "Jelly failed: " + printed


class JellyUnavailable(RuntimeError):
    """The pinned Jelly cannot be run."""


@dataclass(frozen=True)
class PointsToCall:
    """A call edge, in 1-based lines and 0-based UTF-16 columns: where the
    call expression starts and ends, and where the called function's
    expression or declaration starts and ends."""

    file: str
    line: int
    column: int
    end_line: int
    end_column: int
    callee_file: str
    callee_line: int
    callee_column: int
    callee_end_line: int
    callee_end_column: int


def _jelly_version(binary, environ):
    try:
        return subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            env={**environ},
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise JellyUnavailable(f"{binary} cannot be run: {error}") from None


def locate_jelly(environ=None):
    """The ``jelly`` executable: ``$DEEPTHOUGHT_JELLY`` if set, else PATH's
    at the pinned version (as ``jelly --version`` reports), else the pinned
    version that the engine installs into its cache. Raises
    ``JellyUnavailable`` when none can be had."""
    from deepthought.common.tool_provisioning import ToolInstallFailed, npm_package

    environ = os.environ if environ is None else environ
    configured = environ.get(JELLY_ENVIRONMENT_VARIABLE)
    if configured:
        found = Path(configured)
        if not found.is_file():
            raise JellyUnavailable(
                f"${JELLY_ENVIRONMENT_VARIABLE} names no file: {found}"
            )
    else:
        on_path = shutil.which("jelly", path=environ.get("PATH"))
        if on_path and _jelly_version(on_path, environ) == JELLY_VERSION:
            return Path(on_path)
        try:
            installed = npm_package(JELLY_PACKAGE, JELLY_VERSION, environ)
        except ToolInstallFailed as error:
            raise JellyUnavailable(
                "the Jelly call graph is required to analyze JavaScript and "
                f"TypeScript: {error}"
            ) from None
        found = installed / "node_modules" / ".bin" / "jelly"
    version = _jelly_version(found, environ)
    if version != JELLY_VERSION:
        raise JellyUnavailable(
            f"{found} is Jelly {version or 'of unknown version'}, "
            f"{JELLY_VERSION} is required"
        )
    return found


def analyzed_scripts(result):
    """The analyzed JavaScript and TypeScript sources Jelly reads (declaration
    files left out: they hold no code)."""
    return sorted(
        c.file
        for c in result.coverage
        if c.language in {"javascript", "typescript"}
        and c.status in {"analyzed", "partial"}
        and c.file.endswith(_SUFFIXES)
        and not c.file.endswith(_DECLARATIONS)
    )


def _location(text):
    # Jelly writes "file:line:column:end line:end column", columns 1-based.
    file, line, column, end_line, end_column = (int(part) for part in text.split(":"))
    return file, line, column - 1, end_line, end_column - 1


def points_to_calls(root, files, binary, environ=None, timeout=JELLY_TIMEOUT):
    """Every call edge Jelly finds among ``files`` (workspace-relative)."""
    if not files:
        return []
    run = _jelly(root, files, binary, environ, timeout, graph=True)
    if run.returncode or run.graph is None:
        raise RuntimeError(_failure(run, run.log))
    if "Time limit reached" in run.log:
        raise RuntimeError(f"Jelly stopped at its {timeout} s limit")
    return _edges(run.graph)


@dataclass(frozen=True)
class _JellyRun:
    returncode: int
    stdout: str
    stderr: str
    log: str
    # The ``--callgraph-json`` graph, when it was asked for and written.
    graph: dict | None


def _jelly(root, files, binary, environ, timeout, graph, patterns=None):
    """One Jelly run over ``files`` of ``root``: the call graph when
    ``graph``, the calls ``patterns`` ({id: pattern}) match when given. A
    finished run is kept (``jelly-results`` in the cache) under what it
    reads: Jelly and Node, the options, and the workspace's script and JSON
    files with the manifests of its installed packages
    (``--ignore-dependencies``: their code is not analyzed), so the same
    question of the same workspace is answered without running it again."""
    root = Path(root).resolve()
    key = _jelly_key(root, files, binary, environ, timeout, graph, patterns)
    kept = _kept_jelly(key, root)
    if kept is not None:
        return kept
    with tempfile.TemporaryDirectory() as scratch:
        output = Path(scratch) / "callgraph.json"
        given = Path(scratch) / "patterns.json"
        if patterns:
            given.write_text(
                json.dumps(
                    [{"id": i, "pattern": p} for i, p in sorted(patterns.items())]
                ),
                "utf-8",
            )
        completed = run_node(
            [
                str(binary),
                *(("--patterns", str(given)) if patterns else ()),
                *(
                    ("--callgraph-json", str(output), *_CALLGRAPH_OPTIONS)
                    if graph
                    else ()
                ),
                "--ignore-dependencies",
                "--no-tty",
                "--no-print-progress",
                "--timeout",
                str(timeout),
                "--logfile",
                str(Path(scratch) / "jelly.log"),
                "--basedir",
                str(root),
                *files,
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout + 300,
            env=environ,
            sized=True,
        )
        log = (
            (Path(scratch) / "jelly.log").read_text("utf-8", "replace")
            if (Path(scratch) / "jelly.log").is_file()
            else ""
        )
        found = (
            json.loads(output.read_text("utf-8"))
            if graph and not completed.returncode and output.is_file()
            else None
        )
    run = _JellyRun(
        completed.returncode, completed.stdout, completed.stderr, log, found
    )
    if key is not None and not run.returncode and "Time limit reached" not in log:
        _keep_jelly(key, run, root)
    return run


# Bumped when what a kept Jelly run depends on changes.
_JELLY_KEY_VERSION = 1
# The files a Jelly run over a workspace reads: its scripts, and the JSON
# files (package manifests, TypeScript configurations) naming modules.
_READ_SUFFIXES = (*_SUFFIXES, ".json")


def _jelly_key(root, files, binary, environ, timeout, graph, patterns):
    """The digest of what a Jelly run reads (``_jelly``), or None when a
    part of it cannot be read."""
    from hashlib import sha256

    environ = os.environ if environ is None else environ
    digest = sha256()

    def add(*parts):
        for part in parts:
            digest.update(str(part).encode() + b"\0")

    try:
        node = shutil.which("node", path=environ.get("PATH"))
        add(_JELLY_KEY_VERSION, JELLY_VERSION, _file_digest(Path(binary).resolve()))
        add(node and _program(node), timeout, graph, _CALLGRAPH_OPTIONS)
        add(json.dumps(sorted((patterns or {}).items())), len(files), *files)
        for directory, names, found in os.walk(root):
            names[:] = sorted(n for n in names if n not in (".git", "node_modules"))
            if "node_modules" in os.listdir(directory):
                _add_packages(Path(directory) / "node_modules", root, add)
            for name in sorted(found):
                if name.endswith(_READ_SUFFIXES):
                    path = Path(directory) / name
                    add(path.relative_to(root).as_posix(), _file_digest(path))
    except (OSError, ValueError):
        return None
    return digest.hexdigest()


def _add_packages(directory, root, add):
    """The manifests of the packages installed in ``directory``, by name."""
    for entry in sorted(os.listdir(directory)):
        path = directory / entry
        if entry.startswith("@") and path.is_dir():
            for scoped in sorted(os.listdir(path)):
                _add_manifest(path / scoped, f"{entry}/{scoped}", directory, root, add)
        elif not entry.startswith("."):
            _add_manifest(path, entry, directory, root, add)


def _add_manifest(path, name, directory, root, add):
    manifest = path / "package.json"
    if manifest.is_file():
        add(directory.relative_to(root).as_posix(), name, _file_digest(manifest))


def _file_digest(path):
    from hashlib import sha256

    with open(path, "rb") as stream:
        return sha256(stream.read()).hexdigest()


def _program(path):
    """A program by its resolved path, size and modification time."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    return f"{resolved}\0{stat.st_size}\0{stat.st_mtime_ns}"


def _jelly_path(key):
    from deepthought.common.cache import cache_directory

    return cache_directory() / "jelly-results" / key[:2] / f"{key}.json"


# Where a kept run's printed paths name the workspace: a later run reads
# the same files in another copy.
_ROOT = "\0workspace\0"


def _kept_jelly(key, root):
    if key is None:
        return None
    try:
        kept = json.loads(_jelly_path(key).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    for name in ("stdout", "stderr", "log"):
        kept[name] = kept[name].replace(_ROOT, str(root))
    try:
        return _JellyRun(**kept)
    except TypeError:
        return None


def _keep_jelly(key, run, root):
    path = _jelly_path(key)
    kept = vars(run) | {
        name: getattr(run, name).replace(str(root), _ROOT)
        for name in ("stdout", "stderr", "log")
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f".{path.name}.{os.getpid()}")
        staged.write_text(json.dumps(kept), "utf-8")
        os.replace(staged, path)
    except OSError:
        pass


# The call graph options both runs use: only calls whose callee value the
# analysis finds, no edges for callbacks assumed of unanalyzed or native
# code, for getters and setters, or for module loading.
_CALLGRAPH_OPTIONS = (
    "--no-callgraph-external",
    "--no-callgraph-native",
    "--no-callgraph-implicit",
    "--no-callgraph-require",
)


def _edges(graph):
    """The sorted ``PointsToCall`` edges of a ``--callgraph-json`` graph."""
    names = graph["files"]
    calls, functions = graph["calls"], graph["functions"]
    edges = []
    for call, function in graph.get("call2fun", ()):
        site = _location(calls[str(call)])
        callee = _location(functions[str(function)])
        edges.append(
            PointsToCall(names[site[0]], *site[1:], names[callee[0]], *callee[1:])
        )
    return sorted(set(edges), key=lambda e: tuple(map(str, vars(e).values())))


# The keyword a parsed call can start with (below).
_AWAITED = re.compile(rb"await\s+")


def call_spans(result, linked, lines):
    """{(file, line, column, end line, end column): call site id} of the
    script call sites not in ``linked``. The TypeScript grammar reads
    ``await f<T>(...)`` as a call of ``await f`` with type arguments, so
    such a parsed call starts at the keyword; the call expression a call
    graph reports starts after it, and is keyed there too."""
    sites = {}
    for site in result.call_sites:
        if site.id in linked or not site.file.endswith(_SUFFIXES):
            continue
        span = (site.line, site.column, site.end_line, site.end_column)
        sites[(site.file, *span)] = site.id
        awaited = _AWAITED.match(lines.get(site.file, site.line), site.column)
        if awaited is not None and awaited.end() < len(lines.get(site.file, site.line)):
            sites.setdefault((site.file, site.line, awaited.end(), *span[2:]), site.id)
    return sites


def bind_points_to_calls(result, calls, root, linked=frozenset()):
    """{call site id: sorted declaration ids} for the edges whose call is a
    parsed call site starting and ending where Jelly's call expression does,
    not in ``linked``, and whose callee is a parsed function or method whose
    declaration ends where Jelly's function does and holds its start (a
    function written as a variable's value, ``const f = () => {}``,
    included). A function Jelly finds that no declaration spans (an
    anonymous callback, a module's top level) adds nothing."""
    from deepthought.analysis.tools.scip.calls import _Lines, _to_utf8

    lines = _Lines(Path(root).resolve())

    def utf8(file, line, column):
        return _to_utf8(lines.get(file, line), column, "utf-16")

    sites = call_spans(result, linked, lines)
    declared = defaultdict(list)
    for d in result.definitions:
        if d.kind in {"Function", "Method"}:
            declared[(d.file, d.end_line, d.end_column)].append(d)
    targets = defaultdict(set)
    for call in calls:
        site = sites.get(
            (
                call.file,
                call.line,
                utf8(call.file, call.line, call.column),
                call.end_line,
                utf8(call.file, call.end_line, call.end_column),
            )
        )
        if site is None:
            continue
        start = (
            call.callee_line,
            utf8(call.callee_file, call.callee_line, call.callee_column),
        )
        end = utf8(call.callee_file, call.callee_end_line, call.callee_end_column)
        for d in declared.get((call.callee_file, call.callee_end_line, end), ()):
            if (d.line, d.column) <= start:
                targets[site].add(d.id)
    return {site: tuple(sorted(ids)) for site, ids in sorted(targets.items())}


def literal_points_to_calls(result, calls, root, linked=frozenset()):
    """{call site id: sorted (declaration id, first line, last line)} for
    the edges ``bind_points_to_calls`` drops because no declaration is the
    callee: a function literal (an anonymous callback or arrow function).
    Each names the innermost parsed function or method holding the literal,
    whose code the literal's is part of, and the lines the literal spans; a
    literal outside every declaration (a module's top level) gives none."""
    from deepthought.analysis.tools.scip.calls import _Lines, _to_utf8

    lines = _Lines(Path(root).resolve())

    def utf8(file, line, column):
        return _to_utf8(lines.get(file, line), column, "utf-16")

    sites = call_spans(result, linked, lines)
    ends, by_file = set(), defaultdict(list)
    for d in result.definitions:
        if d.kind in {"Function", "Method"}:
            ends.add((d.file, d.end_line, d.end_column))
            by_file[d.file].append(d)
    found = defaultdict(set)
    for call in calls:
        site = sites.get(
            (
                call.file,
                call.line,
                utf8(call.file, call.line, call.column),
                call.end_line,
                utf8(call.file, call.end_line, call.end_column),
            )
        )
        if site is None:
            continue
        end = utf8(call.callee_file, call.callee_end_line, call.callee_end_column)
        if (call.callee_file, call.callee_end_line, end) in ends:
            continue
        start = (
            call.callee_line,
            utf8(call.callee_file, call.callee_line, call.callee_column),
        )
        holding = [
            d
            for d in by_file.get(call.callee_file, ())
            if (d.line, d.column) <= start
            and (call.callee_end_line, end) <= (d.end_line, d.end_column)
        ]
        if holding:
            inner = max(holding, key=lambda d: (d.line, d.column))
            found[site].add((inner.id, call.callee_line, call.callee_end_line))
    return {site: tuple(sorted(held)) for site, held in sorted(found.items())}


@dataclass(frozen=True)
class PatternMatch:
    """A call an access-path pattern matches, in 1-based lines and 0-based
    UTF-8 byte columns: where the call expression starts and ends."""

    pattern: str
    file: str
    line: int
    column: int
    end_line: int
    end_column: int


_MATCH = re.compile(
    r"^Pattern #(?P<id>[A-Za-z0-9_.-]+): .* matches "
    r"(?P<file>.+):(?P<at>\d+:\d+:\d+:\d+) \(confidence: \w+\)$"
)


def pattern_matches(
    root, files, binary, patterns, environ=None, timeout=JELLY_TIMEOUT, calls=None
):
    """The calls among ``files`` (workspace-relative) that Jelly's API usage
    patterns ``patterns`` ({id: access-path pattern}, Jelly's pattern
    language: ``call <kafkajs>.Kafka().producer().send``) match. A pattern
    names a package's export and the chain of calls and reads from it, so a
    call matches wherever the value it is made on flows from: a client made
    in one module and used in another, returned by a helper or awaited.
    Installed packages are not analyzed (as for ``points_to_calls``): the
    package's own code is not needed to follow values out of it. Given a
    list as ``calls``, the same run also adds to it the call edges
    ``points_to_calls`` gives."""
    if not files or not patterns:
        return []
    root = Path(root).resolve()
    run = _jelly(
        root,
        files,
        binary,
        environ,
        timeout,
        graph=calls is not None,
        patterns=patterns,
    )
    if calls is not None and not run.returncode and run.graph is not None:
        calls.extend(_edges(run.graph))
    if run.returncode:
        raise RuntimeError(_failure(run, run.log))
    if "Time limit reached" in run.log:
        raise RuntimeError(f"Jelly stopped at its {timeout} s limit")
    completed, log = run, run.log
    from deepthought.analysis.tools.scip.calls import _Lines, _to_utf8

    lines = _Lines(root)
    found = set()
    for text in (completed.stdout + "\n" + log).splitlines():
        match = _MATCH.match(text.strip())
        if match is None or match["id"] not in patterns:
            continue
        try:
            file = Path(match["file"]).resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        line, column, end_line, end_column = (
            int(part) for part in match["at"].split(":")
        )
        found.add(
            PatternMatch(
                match["id"],
                file,
                line,
                _to_utf8(lines.get(file, line), column - 1, "utf-16"),
                end_line,
                _to_utf8(lines.get(file, end_line), end_column - 1, "utf-16"),
            )
        )
    return sorted(found, key=lambda m: tuple(map(str, vars(m).values())))
