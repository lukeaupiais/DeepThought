"""Which of the engine's own functions a piece of work ran, and whether they
are still the same code.

``trace()`` records, while it is open, every function of this package that
starts in this process (``sys.monitoring``, each function once) and, through
``$DEEPTHOUGHT_CODE_TRACE``, in the Python processes the engine starts (file
reader workers, the call graph helper). ``fingerprint()`` then names that
code by its source: each function that ran by its syntax tree, every module
by its module-level code (imports, constants, class bodies, everything but
function bodies), and the package's other files (Go helpers, data). A
function that never ran is reachable only through one that did, or through
module-level code, so an unchanged fingerprint means the work would run the
same code again. Edits elsewhere in the package leave it unchanged.

Programs the work starts are recorded too (``subprocess.Popen`` audit
events), by their resolved path, size and modification time.
"""

import ast
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading

# The deepthought package: every module a trace can name.
PACKAGE = Path(__file__).resolve().parents[2]
TRACE_VARIABLE = "DEEPTHOUGHT_CODE_TRACE"
# Bumped when what a fingerprint covers changes.
FINGERPRINT_VERSION = 1

_LOCK = threading.Lock()
_ACTIVE = {
    "functions": None,
    "programs": None,
    "trace": None,
    "directory": None,
    # In a traced child process: the file each newly run function and
    # started program is written to at once, so a child that is killed
    # (a worker pool stopped at the end of a walk) has still recorded them.
    "sink": None,
    # The process that opened the sink. A child forked from it (a
    # ``preexec_fn`` that runs package code between fork and exec) writes
    # nothing: another thread may have held the stream's lock at the fork,
    # which the child would then wait on forever.
    "sink_pid": None,
}
# Every package function and program this process has run since recording
# began (``record_process``): what a trace names besides its own, since a
# value the process computed earlier (an analysis kept in memory, a cached
# function's result, a table built at import) can stand in for code that
# then does not run again.
_HISTORY = {
    "functions": set(),
    "programs": set(),
    "since_import": False,
    # False once a child process's record could not be read.
    "complete": True,
}
_TOOL = None


def _monitoring_tool():
    global _TOOL
    if _TOOL is not None:
        return _TOOL
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        return None
    for tool in (3, 4):
        if monitoring.get_tool(tool) is None:
            monitoring.use_tool_id(tool, "deepthought-code-trace")
            prefix = str(PACKAGE) + os.sep

            def started(code, offset):
                if code.co_filename.startswith(prefix):
                    name = (
                        Path(code.co_filename).relative_to(PACKAGE).as_posix(),
                        code.co_qualname,
                    )
                    _HISTORY["functions"].add(name)
                    functions = _ACTIVE["functions"]
                    if functions is not None and name not in functions:
                        functions.add(name)
                        _sink(["function", *name])
                return monitoring.DISABLE

            monitoring.register_callback(tool, monitoring.events.PY_START, started)
            _TOOL = tool
            return tool
    return None


def _audit(event, arguments):
    if event != "subprocess.Popen":
        return
    programs = _ACTIVE["programs"]
    if programs is None:
        programs = set()
        if not _HISTORY["since_import"]:
            return
    executable, argv, _, environment = arguments
    name = executable or (argv[0] if isinstance(argv, (list, tuple)) and argv else argv)
    if name is None:
        return
    name = os.fsdecode(name)
    path = None
    if isinstance(environment, dict):
        path = environment.get("PATH", environment.get(b"PATH"))
        path = os.fsdecode(path) if path is not None else None
    found = shutil.which(name, path=path) if os.sep not in name else name
    if (found or name) not in programs:
        programs.add(found or name)
        _sink(["program", found or name])
    _HISTORY["programs"].add(found or name)


def _sink(entry):
    stream = _ACTIVE["sink"]
    if stream is None or _ACTIVE["sink_pid"] != os.getpid():
        return
    try:
        stream.write(json.dumps(entry) + "\n")
        stream.flush()
    except (OSError, ValueError):
        _ACTIVE["sink"] = None


_AUDITING = False


def _start(functions, programs):
    global _AUDITING
    tool = _monitoring_tool()
    if tool is None:
        return False
    _ACTIVE["functions"], _ACTIVE["programs"] = functions, programs
    if not _AUDITING:
        sys.addaudithook(_audit)
        _AUDITING = True
    # Functions an earlier trace saw are counted again.
    sys.monitoring.restart_events()
    sys.monitoring.set_events(tool, sys.monitoring.events.PY_START)
    return True


def _stop():
    _ACTIVE["functions"] = _ACTIVE["programs"] = None
    if _TOOL is not None and not _HISTORY["since_import"]:
        sys.monitoring.set_events(_TOOL, 0)


def forked():
    """In a child forked while a trace was open: that trace stays the
    parent's, and the child's own traces record afresh (with what the
    process ran before, its history, as any trace does)."""
    _stop()
    _ACTIVE["trace"] = _ACTIVE["directory"] = None
    if _LOCK.locked():
        _LOCK.release()


def record_process():
    """Record from now on every package function this process runs: called
    at import when outputs may be reused, so code run at import counts."""
    global _AUDITING
    tool = _monitoring_tool()
    if tool is None:
        return
    _HISTORY["since_import"] = True
    if not _AUDITING:
        sys.addaudithook(_audit)
        _AUDITING = True
    sys.monitoring.set_events(tool, sys.monitoring.events.PY_START)


class Trace:
    """What one ``trace()`` recorded: ``functions`` {(module path, qualified
    name)}, ``programs`` {path}, with what the process ran before it;
    ``complete`` is False when it could not record (another trace was open,
    no ``sys.monitoring``, or the process did not record from import)."""

    def __init__(self):
        self.functions, self.programs, self.complete = set(), set(), False


@contextmanager
def trace():
    recorded = Trace()
    if not _LOCK.acquire(blocking=False):
        yield recorded
        return
    directory = tempfile.mkdtemp(prefix="deepthought-code-trace-")
    previous = os.environ.get(TRACE_VARIABLE)
    try:
        recorded.complete = _start(recorded.functions, recorded.programs)
        _ACTIVE["trace"], _ACTIVE["directory"] = recorded, directory
        os.environ[TRACE_VARIABLE] = directory
        try:
            yield recorded
        finally:
            _stop()
            _ACTIVE["trace"] = _ACTIVE["directory"] = None
            if previous is None:
                os.environ.pop(TRACE_VARIABLE, None)
            else:
                os.environ[TRACE_VARIABLE] = previous
            # What child processes ran is part of this process's history
            # too: their results (a parsed repository) stay in memory, and a
            # later step can use them without starting the children again.
            children = (set(), set())
            if not _read_children(directory, *children):
                _HISTORY["complete"] = False
            _HISTORY["functions"] |= children[0]
            _HISTORY["programs"] |= children[1]
            recorded.functions |= _HISTORY["functions"]
            recorded.programs |= _HISTORY["programs"]
            if not (_HISTORY["since_import"] and _HISTORY["complete"]):
                recorded.complete = False
    finally:
        shutil.rmtree(directory, ignore_errors=True)
        _LOCK.release()


def so_far():
    """A ``Trace`` of every package function and program this process has
    run so far, and the processes it started under the open trace: what a
    value computed now can depend on. Complete only inside an open trace of
    a process that recorded from import, so that the processes it started
    recorded too."""
    recorded = Trace()
    recorded.functions |= _HISTORY["functions"]
    recorded.programs |= _HISTORY["programs"]
    directory = _ACTIVE["directory"]
    recorded.complete = bool(
        directory
        and _HISTORY["since_import"]
        and _HISTORY["complete"]
        and _read_children(directory, recorded.functions, recorded.programs)
    )
    return recorded


def _read_children(directory, functions, programs):
    """Add what the traced child processes recorded (``trace_child``);
    False when a record cannot be read."""
    complete = True
    for path in Path(directory).glob("*.jsonl"):
        try:
            lines = path.read_text().splitlines()
        except OSError:
            complete = False
            continue
        for line in lines:
            try:
                kind, *value = json.loads(line)
            except (ValueError, TypeError):
                complete = False
                continue
            if kind == "function" and len(value) == 2:
                functions.add(tuple(value))
            elif kind == "program" and len(value) == 1:
                programs.add(value[0])
            else:
                complete = False
    return complete


def trace_child():
    """In a process the engine started while a trace was open: write each
    function and program it runs into the trace's directory as it first
    runs, so the record holds even when the process is killed."""
    directory = os.environ.get(TRACE_VARIABLE)
    if not directory or _ACTIVE["functions"] is not None:
        return
    try:
        stream = open(Path(directory) / f"{os.getpid()}.jsonl", "a")
    except OSError:
        return
    _ACTIVE["sink"], _ACTIVE["sink_pid"] = stream, os.getpid()
    if not _start(set(), set()):
        _ACTIVE["sink"] = None
        stream.close()


def _without_bodies(body):
    """Module-level statements of ``body``: functions and methods left out,
    class bodies kept."""
    kept = []
    for item in body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(item, ast.ClassDef):
            item = ast.ClassDef(
                name=item.name,
                bases=item.bases,
                keywords=item.keywords,
                body=_without_bodies(item.body),
                decorator_list=item.decorator_list,
                type_params=getattr(item, "type_params", []),
            )
        kept.append(item)
    return kept


def _functions(tree):
    """{qualified name: [function node]} as Python names their code."""
    found = {}

    def visit(node, prefix):
        for item in ast.iter_child_nodes(node):
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + item.name
                found.setdefault(name, []).append(item)
                visit(item, name + ".<locals>.")
            elif isinstance(item, ast.ClassDef):
                visit(item, prefix + item.name + ".")
            else:
                visit(item, prefix)

    visit(tree, "")
    return found


_PARSED = {}


def _parsed(relative):
    path = PACKAGE / relative
    try:
        stat = path.stat()
        key = (relative, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None
    if key not in _PARSED:
        try:
            tree = ast.parse(path.read_bytes())
        except (OSError, SyntaxError, ValueError):
            return None
        _PARSED[key] = (tree, _functions(tree))
    return _PARSED[key]


def function_digest(relative, qualname):
    """A digest of the code of function ``qualname`` of package module
    ``relative`` (its enclosing function for a lambda or comprehension;
    "" for module or class level code, which ``package_digest`` covers);
    None when the module or the function is gone."""
    parsed = _parsed(relative)
    if parsed is None:
        return None
    _, functions = parsed
    parts = qualname.split(".")
    while parts:
        name = ".".join(parts)
        if name in functions:
            return sha256(
                "\0".join(ast.dump(node) for node in functions[name]).encode()
            ).hexdigest()
        parts.pop()
    return ""


def package_digest():
    """A digest of every module's module-level code and of the package's
    files other than Python modules."""
    digest = sha256(str(FINGERPRINT_VERSION).encode())
    for path in sorted(PACKAGE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(PACKAGE).as_posix()
        if path.suffix == ".py":
            parsed = _parsed(relative)
            text = (
                ast.dump(ast.Module(_without_bodies(parsed[0].body), []))
                if parsed
                else "unparsed"
            )
        elif path.suffix in {".pyc", ".pyo"}:
            continue
        else:
            text = sha256(path.read_bytes()).hexdigest()
        digest.update(f"{relative}\0{text}\0".encode())
    return digest.hexdigest()


def program_identity(path):
    try:
        resolved = Path(path).resolve()
        stat = resolved.stat()
    except OSError:
        return None
    return f"{resolved}\0{stat.st_size}\0{stat.st_mtime_ns}"


def distributions_digest():
    """The installed Python distributions, by name and version."""
    from importlib import metadata

    names = sorted(
        f"{d.metadata['Name']}=={d.version}"
        for d in metadata.distributions()
        if d.metadata["Name"]
    )
    return sha256("\n".join(names).encode()).hexdigest()


def fingerprint(recorded):
    """{"functions": {...}, "programs": {...}, "package": ..., "python": ...}
    naming the code ``recorded`` ran, as it is now."""
    return {
        "functions": {
            f"{module}\0{name}": function_digest(module, name)
            for module, name in sorted(recorded.functions)
        },
        "programs": {
            path: program_identity(path) for path in sorted(recorded.programs)
        },
        "package": package_digest(),
        "python": f"{sys.version}\0{distributions_digest()}",
    }


def unchanged(kept):
    """Whether the code a kept ``fingerprint`` names is still the same."""
    try:
        if kept["package"] != package_digest():
            return False
        if kept["python"] != f"{sys.version}\0{distributions_digest()}":
            return False
        for key, digest in kept["functions"].items():
            module, name = key.split("\0", 1)
            if digest is None or function_digest(module, name) != digest:
                return False
        for path, identity in kept["programs"].items():
            if identity is None or program_identity(path) != identity:
                return False
    except (KeyError, TypeError, AttributeError, ValueError):
        return False
    return True
