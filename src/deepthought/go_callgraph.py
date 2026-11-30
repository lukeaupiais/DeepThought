"""Go dynamic calls from the pinned x/tools call graph analyses (VTA, RTA).

A Go call through an interface method or a function value runs whatever the
value holds at that point. Variable type analysis (``golang.org/x/tools/go/
callgraph/vta``) answers that from the program's SSA form: for each such
call site, the functions and methods that may reach it. Those edges replace
matching method sets by name (``go_interfaces``) wherever a call is
involved. ``gocallgraph/main.go`` runs it, with rapid type analysis to drop
edges of code the program never reaches, at the pinned ``golang.org/x/tools``
(``GO_CALLGRAPH_VERSION``, its go.mod). It is required where Go is analyzed:
when it is not installed, the engine builds it into its cache, and a tool it
cannot have is an error.

Each package is analyzed as its own program with its tests, offline and
from the module cache, as ``go_facts`` runs the go command.
"""

from collections import defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess

from .go_facts import _environment

GO_CALLGRAPH_MODULE = "golang.org/x/tools"
GO_CALLGRAPH_VERSION = "v0.31.0"
# The producer named on each edge: the x/tools release whose analyses (those
# of its ``callgraph`` command, -algo=vta and -algo=rta) found it.
GO_CALLGRAPH_TOOL = f"callgraph@{GO_CALLGRAPH_VERSION}"
GO_CALLGRAPH_ENVIRONMENT_VARIABLE = "DEEPTHOUGHT_GO_CALLGRAPH"
# gocallgraph's module, and the command ``go install`` makes of it.
GO_CALLGRAPH_PROGRAM = "github.com/lukeaupiais/DeepThought/deepthought-gocallgraph"
GO_CALLGRAPH_COMMAND = "deepthought-gocallgraph"
GO_CALL_VTA = "go.call-vta"


class GoCallgraphUnavailable(RuntimeError):
    """The pinned call graph tool cannot be run."""


@dataclass(frozen=True)
class DynamicCall:
    """A dynamic call edge, in 1-based lines and 0-based UTF-8 columns: the
    call's opening parenthesis, and the start of the callee's name."""

    file: str
    line: int
    lparen: int
    callee_file: str
    callee_line: int
    callee_column: int
    callee_name: str


def _built_from_pin(binary, go, environ):
    try:
        built = subprocess.run(
            [go, "version", "-m", str(binary)],
            capture_output=True,
            text=True,
            timeout=60,
            env={**environ},
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise GoCallgraphUnavailable(f"go cannot be run: {error}") from None
    fields = [line.split() for line in built.splitlines()]
    return ["path", GO_CALLGRAPH_PROGRAM] in (f[:2] for f in fields) and (
        GO_CALLGRAPH_MODULE,
        GO_CALLGRAPH_VERSION,
    ) in {tuple(f[1:3]) for f in fields if f[:1] in (["mod"], ["dep"])}


def locate_go_callgraph(environ=None, go="go"):
    """The gocallgraph binary: ``$DEEPTHOUGHT_GO_CALLGRAPH`` if set, else
    ``deepthought-gocallgraph`` on PATH (``go install`` in its directory, as
    offline hosts need) if built from this source's module with the pinned
    ``golang.org/x/tools`` (as ``go version -m`` reports), else gocallgraph
    built into the cache, which downloads its pinned modules once. Raises
    ``GoCallgraphUnavailable`` when none can be had."""
    from .go_facts import build

    environ = os.environ if environ is None else environ
    configured = environ.get(GO_CALLGRAPH_ENVIRONMENT_VARIABLE)
    if configured:
        found = Path(configured)
        if not found.is_file():
            raise GoCallgraphUnavailable(
                f"${GO_CALLGRAPH_ENVIRONMENT_VARIABLE} names no file: {found}"
            )
    else:
        on_path = shutil.which(GO_CALLGRAPH_COMMAND, path=environ.get("PATH"))
        if on_path and _built_from_pin(on_path, go, environ):
            return Path(on_path)
        toolchain = shutil.which(go, path=environ.get("PATH"))
        if toolchain is None:
            raise GoCallgraphUnavailable(
                "the Go call graph tool is required to analyze Go, and "
                "building it needs go, which is not on PATH"
            )
        try:
            found = build(toolchain, program="gocallgraph")[0]
        except (OSError, subprocess.SubprocessError) as error:
            detail = getattr(error, "stderr", None) or error
            raise GoCallgraphUnavailable(
                f"the Go call graph tool is required to analyze Go: {detail}"
            ) from None
    if not _built_from_pin(found, go, environ):
        raise GoCallgraphUnavailable(
            f"{found} is not built from {GO_CALLGRAPH_PROGRAM} with "
            f"{GO_CALLGRAPH_MODULE} {GO_CALLGRAPH_VERSION}"
        )
    return found


# One callgraph -algo=vta run over a large package's program (its tests and
# everything they import) was measured at up to 4.8 GB resident on Gitpod;
# gocallgraph holds one call graph at a time, as it did.
WORKER_MEMORY_BYTES = 6_000_000_000
WORKERS_VARIABLE = "DEEPTHOUGHT_GO_CALLGRAPH_WORKERS"


def available_memory():
    """Bytes this process may still use: the smaller of the kernel's
    MemAvailable and the room left under a cgroup v2 memory limit; None when
    neither can be read."""
    limits = []
    try:
        with open("/proc/meminfo") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    limits.append(int(line.split()[1]) * 1024)
                    break
    except (OSError, ValueError, IndexError):
        pass
    try:
        maximum = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        if maximum != "max":
            current = int(Path("/sys/fs/cgroup/memory.current").read_text())
            limits.append(max(0, int(maximum) - current))
    except (OSError, ValueError):
        pass
    return min(limits) if limits else None


def callgraph_workers(environ=None, cpus=None, memory=None):
    """How many call graph programs run at once: ``$DEEPTHOUGHT_GO_CALLGRAPH_
    WORKERS`` when set, else one per CPU but no more than the available
    memory holds at ``WORKER_MEMORY_BYTES`` each, and at least one."""
    environ = os.environ if environ is None else environ
    configured = environ.get(WORKERS_VARIABLE)
    if configured:
        try:
            workers = int(configured)
        except ValueError:
            workers = 0
        if workers < 1:
            raise ValueError(
                f"{WORKERS_VARIABLE} must be a positive whole number, not "
                f"{configured!r}"
            )
        return workers
    cpus = (os.cpu_count() or 1) if cpus is None else cpus
    memory = available_memory() if memory is None else memory
    if memory is None:
        return cpus
    return max(1, min(cpus, memory // WORKER_MEMORY_BYTES))


def dynamic_calls(root, packages, binary, go="go", timeout=1200):
    """(dynamic call edges, failures) for ``packages``, {module directory
    relative to ``root`` ("" for the root): package directories relative to
    the module ("." for its own)}.

    Each package is its own program, loaded with its tests: a Go binary is
    one main package or one package's tests with what they import, so
    values of two programs never meet. Analyzing them together would let a
    type of one example's main package reach a call in another package's
    tests. An edge is one VTA and RTA both report (see gocallgraph), whose
    call site and callee are both in files under ``root``, over every
    program, deduplicated and sorted. Failures are {package directory
    relative to ``root``: the tool's error} for each package it could not
    load (a dependency missing from the module cache, a type error), which
    yields no edges."""
    from concurrent.futures import ThreadPoolExecutor
    import tempfile
    import threading

    root = Path(root).resolve()
    programs = [
        (module, package) for module in sorted(packages) for package in packages[module]
    ]
    # A program starts only while free memory holds one more besides the
    # share each running one may still grow into, and one always may: a
    # fixed pool of a run per CPU was killed for memory on Gitpod (15 GB,
    # 4 CPUs) with each run at 3 to 4 GB.
    gate = threading.Condition()
    running = [0]

    def admitted():
        with gate:
            while running[0]:
                free = available_memory()
                if free is None or free >= (running[0] + 1) * WORKER_MEMORY_BYTES:
                    break
                gate.wait(timeout=1)
            running[0] += 1

    def finished():
        with gate:
            running[0] -= 1
            gate.notify_all()

    def run(program):
        """(exit status, dynamic edges, stderr tail): the tool's output is
        read line by line, never held whole."""
        module, package = program
        with tempfile.TemporaryFile(mode="w+") as errors:
            process = subprocess.Popen(
                [str(binary), str(root), "./" + package if package != "." else "."],
                cwd=root / module,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                env=_environment(go),
            )
            timer = threading.Timer(timeout, process.kill)
            timer.start()
            try:
                found = edges(process.stdout)
                status = process.wait()
            finally:
                timer.cancel()
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()
            errors.seek(0)
            return status, found, errors.read()[-4000:]

    def edges(lines):
        found = set()
        for line in lines:
            fields = line.rstrip("\n").split("\t")
            if len(fields) != 7:
                continue
            site = _relative(root, fields[0])
            callee = _relative(root, fields[3])
            if site is None or callee is None:
                continue
            found.add(
                DynamicCall(
                    site,
                    int(fields[1]),
                    int(fields[2]) - 1,
                    callee,
                    int(fields[4]),
                    int(fields[5]) - 1,
                    fields[6],
                )
            )
        return found

    def analyze(program):
        admitted()
        try:
            return run(program)
        finally:
            finished()

    found, failures = set(), {}
    with ThreadPoolExecutor(max_workers=callgraph_workers()) as pool:
        for (module, package), (status, edges_, errors) in zip(
            programs, pool.map(analyze, programs)
        ):
            if status != 0:
                name = Path(os.path.normpath(os.path.join(module or ".", package)))
                failures[name.as_posix()] = errors.strip()[-2000:]
                continue
            found |= edges_
    return sorted(found, key=lambda c: tuple(vars(c).values())), failures


def _relative(root, path):
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except ValueError:
        return None


def bind_dynamic_calls(result, calls):
    """{call site id: sorted declaration ids} for the dynamic calls whose
    site is a parsed call site (its callee's last name ends at the opening
    parenthesis) and whose callee is a parsed function or method of that
    name starting there."""
    sites = {}
    for site in result.call_sites:
        if site.callee_at is None or not site.file.endswith(".go"):
            continue
        line, column = site.callee_at
        name = site.callee.rsplit(".", 1)[-1].encode("utf-8")
        sites[(site.file, line, column + len(name))] = site.id
    declared = {}
    for d in result.definitions:
        if d.kind in {"Function", "Method"} and d.file.endswith(".go"):
            declared.setdefault((d.file, d.symbol.rsplit(".", 1)[-1]), []).append(d)
    targets = defaultdict(set)
    for call in calls:
        site = sites.get((call.file, call.line, call.lparen))
        if site is None:
            continue
        for d in declared.get((call.callee_file, call.callee_name), ()):
            if (
                (d.line, d.column)
                <= (call.callee_line, call.callee_column)
                <= (
                    d.end_line,
                    d.end_column,
                )
            ):
                targets[site].add(d.id)
    return {site: tuple(sorted(ids)) for site, ids in sorted(targets.items())}
