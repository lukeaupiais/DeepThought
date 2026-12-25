"""Go dynamic calls from the pinned x/tools call graph analyses (VTA, RTA).

A Go call through an interface method or a function value runs whatever the
value holds at that point. Variable type analysis (``golang.org/x/tools/go/
callgraph/vta``) answers that from the program's SSA form: for each such
call site, the functions and methods that may reach it. Those edges replace
matching method sets by name (``go_interfaces``) wherever a call is
involved. ``native/gocallgraph/main.go`` runs it, with rapid type analysis to drop
edges of code the program never reaches, at the pinned ``golang.org/x/tools``
(``GO_CALLGRAPH_VERSION``, its go.mod). It is required where Go is analyzed:
when it is not installed, the engine builds it into its cache, and a tool it
cannot have is an error.

Each package is analyzed as its own program with its tests, offline and
from the module cache, as ``go_facts`` runs the go command. A module's
programs that load mostly the same packages share one run
(``program_batches``): it loads and builds what they import once, then
analyzes each program over its own packages alone, with the edges separate
runs give (on utask's 61 programs and shiori's 24, byte-identical in about
half the time).
"""

import atexit
from collections import defaultdict
from dataclasses import dataclass
import hashlib
from importlib import resources
import json
import os
import posixpath
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys

from deepthought.common.path_patterns import matches_any
from .facts import (
    _environment,
    _go_directives,
    _info,
    declared_toolchain,
    module_environment,
    directory_digest as _directory_digest,
    file_digest as _file_digest,
)
from deepthought.common.cache import cache_directory
from deepthought.common.memory import (
    available_memory,
    heavy_programs_directory,
    heavy_programs_running,
    resident_bytes,
    swap_free,
    swapped_bytes,
)

GO_CALLGRAPH_MODULE = "golang.org/x/tools"
GO_CALLGRAPH_VERSION = "v0.53.0"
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
    call's opening parenthesis, and the start of the callee's name; with
    the type arguments of the caller's and the callee's instantiations
    ("" where the function is not generic)."""

    file: str
    line: int
    lparen: int
    callee_file: str
    callee_line: int
    callee_column: int
    callee_name: str
    caller_args: str = ""
    callee_args: str = ""
    # Where a function literal callee ends (its closing brace, 1-based line,
    # 0-based column); 0 for a declared function.
    callee_end_line: int = 0
    callee_end_column: int = 0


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
    return (
        ["path", GO_CALLGRAPH_PROGRAM] in (f[:2] for f in fields)
        and (GO_CALLGRAPH_MODULE, GO_CALLGRAPH_VERSION)
        in {tuple(f[1:3]) for f in fields if f[:1] in (["mod"], ["dep"])}
        and _reads_toolchain(fields[0][-1] if fields and fields[0] else "", go, environ)
    )


def _language_version(text):
    """(major, minor) of a Go version such as "go1.27.3", or None."""
    match = re.match(r"go(\d+)\.(\d+)", text or "")
    return (int(match[1]), int(match[2])) if match else None


def _reads_toolchain(built_with, go, environ):
    """Whether a tool built with Go ``built_with`` can type-check what
    ``go`` lists: go/types refuses source of a newer language version
    than its own ("package requires newer Go version go1.27 (application
    built with go1.26)"), the standard library's included, so every
    package would fail to load."""
    try:
        running = subprocess.run(
            [go, "env", "GOVERSION"],
            capture_output=True,
            text=True,
            timeout=60,
            env={**environ},
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise GoCallgraphUnavailable(f"go cannot be run: {error}") from None
    built, needed = _language_version(built_with), _language_version(running)
    return built is not None and (needed is None or built >= needed)


def locate_go_callgraph(environ=None, go="go"):
    """The gocallgraph binary: ``$DEEPTHOUGHT_GO_CALLGRAPH`` if set, else
    ``deepthought-gocallgraph`` on PATH (``go install`` in its directory, as
    offline hosts need) if built from this source's module with the pinned
    ``golang.org/x/tools`` (as ``go version -m`` reports) by a Go no older
    than the ``go`` it runs with (``_reads_toolchain``), else gocallgraph
    built into the cache, which downloads its pinned modules once. Raises
    ``GoCallgraphUnavailable`` when none can be had."""
    from .facts import build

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
            found = build(
                toolchain,
                program="gocallgraph",
                directory=resources.files(__package__).joinpath(
                    "native", "gocallgraph"
                ),
            )[0]
        except (OSError, subprocess.SubprocessError) as error:
            detail = getattr(error, "stderr", None) or error
            raise GoCallgraphUnavailable(
                f"the Go call graph tool is required to analyze Go: {detail}"
            ) from None
    if not _built_from_pin(found, go, environ):
        raise GoCallgraphUnavailable(
            f"{found} is not built from {GO_CALLGRAPH_PROGRAM} with "
            f"{GO_CALLGRAPH_MODULE} {GO_CALLGRAPH_VERSION} by a Go at least "
            "as new as the go command it runs with"
        )
    return found


# What one program is expected to take, and its Go memory limit
# (GOMEMLIMIT), near which its collector works harder instead of letting the
# heap grow to twice what is live. On a large Go monorepo most package
# programs (a package's tests and everything they import) peaked under 2 GB;
# the largest at 5.6 GB. Reserving that much for
# every program ran them one at a time; a program that outgrows its share
# beside others and is killed for memory runs again alone (dynamic_calls).
WORKER_MEMORY_BYTES = 4_000_000_000
WORKERS_VARIABLE = "DEEPTHOUGHT_GO_CALLGRAPH_WORKERS"
# Free memory (less the running programs' swap) under which one of several
# running programs is stopped until the others finish.
PAUSE_RESERVE_BYTES = 512_000_000


def callgraph_workers(environ=None, cpus=None):
    """How many call graph programs may run at once: ``$DEEPTHOUGHT_GO_
    CALLGRAPH_WORKERS`` when set, else one per CPU; the memory gate of
    ``dynamic_calls`` admits each only while memory holds it."""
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
    return (os.cpu_count() or 1) if cpus is None else cpus


def admits(free, resident, share=WORKER_MEMORY_BYTES):
    """Whether another program may start: free memory must hold its share
    and the room each running program (``resident``, its resident bytes,
    None when unknown) may still grow into, up to its share. Free memory
    already leaves out what the running ones hold."""
    if free is None:
        return True
    growth = sum(share if r is None else max(0, share - r) for r in resident)
    return free >= share + growth


def joined_modules(root, modules, go, scratch):
    """{module directory: modfile} for each of ``modules`` (directories
    relative to ``root`` holding a go.mod) that requires another module the
    repository holds, or that a committed go.work uses (it may name no
    sibling it imports): a copy of its go.mod in ``scratch`` replacing each
    held module with the repository's own directory, as the ``go.work`` a
    developer joins the repository's modules with does (often generated,
    not committed), with what that needs downloaded
    (``go_facts.module_files``, ``go_facts.download``). Without it the
    module is checked against a published release of its sibling, which
    lacks what the sibling's code beside it declares. A vendored module
    builds from its vendor directory and is left as it is."""
    from deepthought.common.walk import is_go_vendor
    from .dependencies import committed_workspace
    from .facts import download, held_modules, module_files, module_path

    root = Path(root)
    texts = {}
    for module in modules:
        try:
            texts[module] = (root / module / "go.mod").read_text("utf-8", "replace")
        except OSError:
            continue
    held = held_modules(root, texts)
    found = {}
    for module, text in sorted(texts.items()):
        own = module_path(text)
        required = {
            tokens[0].strip('"')
            for verb, tokens in _go_directives(text)
            if verb == "require" and tokens
        }
        if is_go_vendor(root / module / "vendor"):
            continue
        if not any(
            p in held and p != own for p in required
        ) and not committed_workspace(go, root, module):
            continue
        place = Path(scratch) / (module or "_root")
        place.mkdir(parents=True, exist_ok=True)
        try:
            modfile = module_files(root / module, place, held)
        except OSError:
            continue
        download(go, root / module, modfile)
        found[module] = modfile
    return found


def module_go(go, root, module):
    """The Go command ``module`` is loaded with: the toolchain its go.mod
    asks for when the module cache holds it (``declared_toolchain``), else
    ``go``."""
    try:
        text = (Path(root) / module / "go.mod").read_text()
        return declared_toolchain(go, _info(go), text)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return go


def _module_settings(environment, root, module, modfiles, go=None):
    """The go command's environment for ``module``: ``module_environment``,
    reading the joined go.mod copy ``modfiles`` holds for it, with the
    module's own toolchain (``module_go``) first on PATH and its GOROOT when
    ``go`` is given."""
    settings = module_environment(environment, Path(root) / module)
    command = module_go(go, root, module) if go is not None else None
    if command is not None and command != go:
        try:
            goroot = _info(command)["GOROOT"]
        except (OSError, subprocess.SubprocessError):
            goroot = None
        if goroot:
            settings = {
                **settings,
                "PATH": os.path.dirname(command)
                + os.pathsep
                + settings.get("PATH", ""),
                "GOROOT": goroot,
            }
    modfile = modfiles.get(module)
    if modfile is None:
        return settings
    flags = [
        f for f in settings.get("GOFLAGS", "").split() if not f.startswith("-modfile=")
    ]
    return {**settings, "GOFLAGS": " ".join([*flags, f"-modfile={modfile}"])}


def dynamic_calls(root, packages, binary, go="go", timeout=1200, without_tests=None):
    """``_dynamic_calls`` over the repository's modules joined
    (``joined_modules``)."""
    from deepthought.common import scratch as scratch_directories

    from . import generated as go_generated

    with scratch_directories.temporary_directory("deepthought-gowork-") as scratch:
        modfiles = joined_modules(root, sorted(packages), go, scratch)
        # Go code the repository generates from its .proto files at build
        # time and does not commit (``go_generated``): without it the
        # packages using it do not type-check and yield no edges.
        generated = go_generated.generate(root, packages, scratch)
        calls, failures = _dynamic_calls(
            root,
            packages,
            binary,
            go,
            timeout,
            without_tests,
            modfiles,
            generated.overlay,
        )
        for what, why in generated.failures.items():
            failures.setdefault(f"generated code: {what}", why)
        return calls, failures


def _dynamic_calls(
    root,
    packages,
    binary,
    go="go",
    timeout=1200,
    without_tests=None,
    modfiles=None,
    overlay=None,
):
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
    yields no edges.

    A program the kernel killed again when it ran alone runs once more
    without its test files, a far smaller program: its package's own
    dynamic calls are kept, and ``without_tests`` (a dict, when given)
    gets {package directory: why} for each such program.

    ``overlay`` ({absolute path: file standing in for it}) adds files the
    go command loads as if they were at those paths (``go_generated``); no
    edge whose call site or callee lies in one of them is kept."""
    from concurrent.futures import ThreadPoolExecutor
    import tempfile
    import threading

    root = Path(root).resolve()
    programs = [
        (module, package) for module in sorted(packages) for package in packages[module]
    ]
    # A program starts only while free memory holds its share besides the
    # room each running one may still grow into, and one always may: a
    # fixed pool of a run per CPU was killed for memory on a large Go
    # monorepo (15 GB, 4 CPUs) with each run at 3 to 4 GB. Reserving a whole share for each
    # running program on top of what it already held left one running at a
    # time there, with the analysis process holding 3 GB.
    gate = threading.Condition()
    running = {}  # thread: the pid of its program, None until started
    # Programs stopped (SIGSTOP) while others ran out of memory beside
    # them, oldest first: a program outgrows its share past what admission
    # foresaw (two of grafana's packages reached 7 GB each on a 14 GB box
    # and paged each other for hours). A stopped program's pages swap out
    # once and stay out, as a waiting process's do; it continues when no
    # other program runs.
    paused = []
    # Programs ended for memory beside others (no swap to stop them into):
    # they run again, whatever room they had.
    shed = set()
    environment = {
        **_environment(go),
        "GOMEMLIMIT": str(WORKER_MEMORY_BYTES),
    }
    overlay = {str(Path(k).resolve()): v for k, v in (overlay or {}).items()}
    standing, overlaid = set(), ""
    if overlay:
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", prefix="deepthought-overlay-", delete=False
        )
        with handle:
            json.dump({"Replace": overlay}, handle)
        environment["GOCALLGRAPH_OVERLAY"] = handle.name
        standing = {_relative(root, path) for path in overlay}
        digest = hashlib.sha256()
        for path in sorted(overlay):
            digest.update(path.encode() + b"\0" + _file_digest(overlay[path]).encode())
        overlaid = digest.hexdigest()

    def free():
        """Free memory less what the running programs hold in swap (they
        take it back as they run); the swap of the analysis and of others,
        waiting while the programs run, is left out: counting it held a
        15 GB box whose analysis sat 4 GB in swap to one program at a
        time, though programs beside it never needed those pages."""
        found = available_memory(swap=False)
        if found is None:
            return None
        pids = [
            pid for pid in running.values() if pid is not None and pid not in paused
        ]
        return max(0, found - sum(swapped_bytes(pid) for pid in pids))

    def balance():
        """Stop the youngest of several running programs while free memory
        is under the reserve, and continue the oldest stopped one when no
        other runs or memory holds it beside them. Other memory-heavy
        programs of this process (``heavy_program``: the SCIP indexers the
        call graph starts beside) count as running ones: a program is
        stopped for them too, and continues once they are done. Called with
        the gate held."""
        active = [
            pid for pid in running.values() if pid is not None and pid not in shed
        ]
        moving = [pid for pid in active if pid not in paused]
        others = heavy_programs_running()
        if len(moving) > 1 or (moving and others):
            room = free()
            if room is not None and room < PAUSE_RESERVE_BYTES:
                youngest = moving[-1]
                if swap_free() < (resident_bytes(youngest) or 0):
                    # Stopped, it would keep its memory: with no swap to
                    # page it out, the kernel would then kill a program
                    # for memory anyway, the one that has run longest
                    # among them. The youngest goes instead, losing the
                    # least work, and runs again once the others are done
                    # (as a program the kernel killed does).
                    try:
                        os.kill(youngest, signal.SIGKILL)
                    except OSError:
                        pass
                    shed.add(youngest)
                    return
                try:
                    os.kill(youngest, signal.SIGSTOP)
                except OSError:
                    return
                paused.append(youngest)
                return
        if paused and (moving or others):
            # The oldest stopped program continues beside the running ones
            # once free memory holds what it has swapped out and the room
            # each may still grow into, above the reserve: left stopped
            # until no other runs, a box whose programs outgrew it once ran
            # one program at a time from then on.
            room = free()
            if room is None:
                return
            oldest = paused[0]
            held = resident_bytes(oldest)
            growth = sum(
                WORKER_MEMORY_BYTES if r is None else max(0, WORKER_MEMORY_BYTES - r)
                for r in [*(resident_bytes(pid) for pid in moving), held]
            )
            if room < swapped_bytes(oldest) + growth + PAUSE_RESERVE_BYTES:
                return
        if paused:
            oldest = paused.pop(0)
            try:
                os.kill(oldest, signal.SIGCONT)
            except OSError:
                pass

    def admitted(alone=False):
        # A program waits while others run (call graph programs, or the
        # heavy programs of ``heavy_program``) and free memory does not
        # hold it beside them; with nothing else running one always starts.
        # ``alone``: a run the gate ended beside others waits until none
        # runs, so it is not ended again.
        with gate:
            while (running or heavy_programs_running()) and (
                alone
                or paused
                or not admits(
                    free(),
                    [
                        None if pid is None else resident_bytes(pid)
                        for pid in running.values()
                    ],
                )
            ):
                gate.wait(timeout=1)
            running[threading.get_ident()] = None

    # The pid of each thread's latest program: whether the gate ended it.
    latest = {}

    def started(pid):
        with gate:
            latest[threading.get_ident()] = pid
            if threading.get_ident() in running:
                running[threading.get_ident()] = pid

    def crowded_out():
        """Whether the gate ended this thread's latest program for others."""
        with gate:
            return latest.get(threading.get_ident()) in shed

    def finished():
        with gate:
            pid = running.pop(threading.get_ident())
            if pid in paused:
                paused.remove(pid)
            balance()
            gate.notify_all()

    # The memory each program last had to grow into (free memory plus what
    # it held), sampled while it runs: what a kernel kill left it.
    rooms = {}

    def watch(program, process, done, expire, limit):
        """Samples the program's room, keeps the programs within memory
        (``balance``) and expires the program after ``limit`` seconds of
        running, the time it spent stopped not counted."""
        ran = 0.0
        while not done.wait(0.5):
            with gate:
                balance()
                stopped = process.pid in paused
                ended = process.pid in shed
            if ended:
                rooms.pop(program, None)
                return
            if stopped:
                continue
            ran += 0.5
            if ran >= limit:
                expire()
                return
            free, held = available_memory(), resident_bytes(process.pid)
            if free is not None and held is not None:
                rooms[program] = free + held

    def run(program, tests=True, batch=None):
        """(exit status, dynamic edges, stderr tail, timed out): the tool's
        output is read line by line, never held whole. With ``batch`` (the
        module's programs, ``program`` then being any one of them), one run
        analyzes each of them as its own program (GOCALLGRAPH_EACH), and the
        edges are {program: its edges} for those it printed."""
        module, package = program
        settings = _module_settings(environment, root, module, modfiles or {}, go)
        if not tests:
            settings = {**settings, "GOCALLGRAPH_TESTS": "0"}
        if batch is not None:
            settings = {**settings, "GOCALLGRAPH_EACH": "1"}
        named = {
            ("./" + package if package != "." else "."): (module, package)
            for module, package in (batch or [program])
        }
        with tempfile.TemporaryFile(mode="w+") as errors:
            process = subprocess.Popen(
                [str(binary), str(root), *named],
                cwd=root / module,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                env=settings,
                preexec_fn=_first_to_go,
            )
            started(process.pid)
            expired = threading.Event()

            def expire():
                expired.set()
                process.kill()

            done = threading.Event()
            watcher = threading.Thread(
                target=watch,
                args=(
                    program if batch is None else tuple(batch),
                    process,
                    done,
                    expire,
                    timeout * len(named),
                ),
                daemon=True,
            )
            watcher.start()
            try:
                found = (
                    edges(process.stdout)
                    if batch is None
                    else each_edges(process.stdout, named)
                )
                status = process.wait()
            finally:
                done.set()
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()
            errors.seek(0)
            return status, found, errors.read()[-4000:], expired.is_set()

    def each_edges(lines, named):
        """{program: its result} from a run of several: each program's edges
        follow a ``## pattern`` line naming it; a program that did not load
        has instead the errors a run of it alone prints, each line after
        ``#! ``, and fails with them."""
        found, state = {}, {"next": None, "ended": False}

        def section(failed):
            for line in lines:
                if line.startswith("## "):
                    state["next"] = line[3:].rstrip("\n")
                    return
                if line.startswith("#! "):
                    failed.append(line[3:])
                    continue
                yield line
            state["ended"] = True

        while not state["ended"]:
            program = named.get(state["next"])
            failed = []
            got = edges(section(failed))
            if program is None:
                continue
            if failed:
                found[program] = kept(
                    program, (1, set(), "".join(failed)[-4000:], False)
                )
                continue
            found[program] = (0, got, "", False)
            # A section is whole once the next begins, and kept then, so a
            # run stopped part way keeps the programs it finished. The last
            # is whole only when the run ended well (``batched``).
            if not state["ended"]:
                kept(program, found[program])
        found["last"] = program
        return found

    def edges(lines):
        found = set()
        for line in lines:
            fields = line.rstrip("\n").split("\t")
            # Seven fields: the line format from before instantiations were
            # printed; nine: from before literals' ends were.
            if len(fields) == 7:
                fields += ["", ""]
            if len(fields) == 9:
                fields += ["0", "1"]
            if len(fields) != 11:
                continue
            site = _relative(root, fields[0])
            callee = _relative(root, fields[3])
            if site is None or callee is None or {site, callee} & standing:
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
                    fields[7],
                    fields[8],
                    int(fields[9]),
                    max(int(fields[10]) - 1, 0),
                )
            )
        return found

    closures, failing = {}, set()
    keys = program_keys(
        root, packages, binary, go, environment, modfiles, closures, failing, overlaid
    )

    def kept(program, result):
        # Kept as soon as it finishes, so a run stopped part way through
        # (the machine reclaimed, the user interrupting) still saves what
        # it has already analyzed.
        if result[0] == 0:
            _store(keys.get(program), result[1])
        elif result[0] > 0 and not result[3] and program in failing:
            # A program whose packages do not load fails the same way each
            # time its inputs are the same.
            _store_failure(keys.get(program), result[0], result[2])
        return result

    def analyze(program):
        alone = False
        while True:
            admitted(alone)
            try:
                result = run(program)
                crowded = crowded_out()
            finally:
                finished()
            if not crowded:
                return kept(program, result)
            alone = True

    def batched(batch, alone=False):
        """({program: result} for the programs of ``batch`` one run analyzed,
        whether the run was killed, whether the gate ended it for others):
        the others run after it."""
        admitted(alone)
        try:
            status, found, errors, timed_out = run(batch[0], batch=batch)
            crowded = crowded_out()
        finally:
            finished()
        last = found.pop("last", None)
        if status != 0:
            if last in found and found[last][0] == 0:
                found.pop(last)
        elif last in found:
            kept(last, found[last])
        return found, status < 0 and not timed_out, crowded

    results = [_cached(keys.get(program)) for program in programs]
    pending = [n for n, result in enumerate(results) if result is None]
    workers = callgraph_workers()
    batches = program_batches([programs[n] for n in pending], closures, workers)
    # The unfinished programs of a batch the kernel killed (a crowded
    # moment: programs beside it held memory too) run together once more,
    # after the other batches: alone, each loads again what they share. On
    # argo-cd a batch killed part way left 80 programs to run alone, each
    # loading the module's 3 GB of dependencies for 3 minutes.
    # A batch runs again while each try finishes some of its programs, and
    # once more when its first try finished none (killed while it loaded
    # them all); one killed then runs its programs alone. It runs again
    # whole: a program's edges come from the batch it is analyzed in (one
    # VTA over the batch's functions), so its unfinished programs get the
    # edges an unkilled run gives them, whatever memory the machine had.
    # A run the gate ended for others (``balance``) is not a try: it runs
    # again whole once nothing else runs.
    position = {programs[number]: number for number in pending}
    attempts = [(batch, len(batch), True, False) for batch in batches]
    while attempts:
        again = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tries = pool.map(
                lambda attempt: batched(attempt[0], alone=attempt[3]), attempts
            )
            for (batch, waiting, first, _), (done, killed, crowded) in zip(
                attempts, tries
            ):
                for program, result in done.items():
                    if program in position and results[position[program]] is None:
                        results[position[program]] = result
                left = [p for p in batch if results[position[p]] is None]
                if crowded and len(left) > 1:
                    again.append((batch, len(left), first, True))
                elif killed and len(left) > 1 and (first or len(left) < waiting):
                    again.append((batch, len(left), False, False))
        attempts = again
    pending = [n for n, result in enumerate(results) if result is None]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for number, result in zip(
            pending, pool.map(analyze, [programs[n] for n in pending])
        ):
            results[number] = result
    # A program killed by a signal it did not ask for, while others ran, was
    # most likely stopped by the kernel for memory they held too: it runs
    # again alone, so a crowded moment costs time, not its edges. Only when
    # free memory now well exceeds (by a tenth) the room it had when it was
    # killed: run again
    # in no more room, it is killed again, and the kernel, freeing memory
    # for whatever asks next, may stop the analysis itself.
    for number, (status, _, _, timed_out) in enumerate(results):
        if status < 0 and not timed_out:
            program = programs[number]
            free, room = available_memory(), rooms.get(program)
            if free is not None and room is not None and free <= room * 1.1:
                results[number] = (
                    status,
                    set(),
                    f"stopped for memory: it had {room / 1e9:.1f} GB to grow "
                    f"into and {free / 1e9:.1f} GB is free beside the analysis",
                    False,
                )
                continue
            result = run(program)
            if result[0] < 0 and not result[3]:
                # Killed again alone: with its tests it does not fit.
                alone = rooms.get(program)
                again = run(program, tests=False)
                if again[0] == 0:
                    if without_tests is not None:
                        name = Path(
                            os.path.normpath(
                                os.path.join(program[0] or ".", program[1])
                            )
                        )
                        without_tests[name.as_posix()] = (
                            "loaded without its test files: with them it was "
                            "killed for memory when run alone"
                            + (f" ({alone / 1e9:.1f} GB to grow into)" if alone else "")
                        )
                    result = again
                else:
                    result = (
                        result[0],
                        set(),
                        f"killed by signal {-result[0]} when run alone, and "
                        "again without its test files: the kernel stops a "
                        "program for memory"
                        + (f" ({alone / 1e9:.1f} GB to grow into)" if alone else ""),
                        False,
                    )
            results[number] = kept(program, result) if result[0] == 0 else result
    found, failures = set(), {}
    for (module, package), (status, edges_, errors, _) in zip(programs, results):
        if status != 0:
            name = Path(os.path.normpath(os.path.join(module or ".", package)))
            failures[name.as_posix()] = errors.strip()[-2000:]
            continue
        found |= edges_
    if overlay:
        Path(environment["GOCALLGRAPH_OVERLAY"]).unlink(missing_ok=True)
    return sorted(found, key=lambda c: tuple(vars(c).values())), failures


# Bumped when what a cached program's edges mean changes.
RESULTS_VERSION = 2


# How far the packages a batch of programs loads together may exceed those
# of its largest program: a quarter more, and a few small packages more
# (programs of a few packages each take little memory together). A run's
# memory follows what it loads, and programs share most of what they
# import, but a package's tests compile the packages between it and them
# again (``x [x.test]``), which no other program loads.
BATCH_GROWTH = 1.25
BATCH_SLACK = 100
# "0" analyzes every program in a run of its own.
BATCH_VARIABLE = "DEEPTHOUGHT_GO_CALLGRAPH_BATCH"


def program_batches(programs, closures, workers):
    """The programs to analyze together, each batch one module's, in one run
    that loads and builds what they import once: programs in order, a batch
    taking the next while the packages they load together stay within
    ``BATCH_GROWTH`` and ``BATCH_SLACK`` of its largest program's. The
    batches do not depend on ``workers``: split to fill the cores, each
    batch loaded and analyzed again what the others share (zitadel, 4
    cores: 4 batches of 100 programs instead of 1 of 405), and a program's
    edges depended on the machine's core count. A program
    without a known closure, or alone, runs by itself, as every program does
    when ``$DEEPTHOUGHT_GO_CALLGRAPH_BATCH`` is "0"."""
    batches = []
    if os.environ.get(BATCH_VARIABLE) == "0":
        return batches
    by_module = defaultdict(list)
    for program in programs:
        if program in closures:
            by_module[program[0]].append(program)
    for module in sorted(by_module):
        members = by_module[module]
        batch, union, largest = [], set(), 0
        for program in members:
            closure = closures[program]
            grown = union | closure
            if batch and (
                len(grown) > BATCH_GROWTH * max(largest, len(closure)) + BATCH_SLACK
            ):
                batches.append(batch)
                batch, union, largest, grown = [], set(), 0, set(closure)
            batch.append(program)
            union, largest = grown, max(largest, len(closure))
        batches.append(batch)
    return [batch for batch in batches if len(batch) > 1]


def program_keys(
    root,
    packages,
    binary,
    go="go",
    environment=None,
    modfiles=None,
    closures=None,
    failing=None,
    overlaid="",
):
    """{(module, package): key} naming each program's edges by what decides
    them: the files overlaid on the tree (``overlaid``, a digest), the tool binary, the toolchain and build settings, and every
    package the program loads (``go list -deps -test``), a directory under
    ``root`` (or outside the module cache and the toolchain) by the bytes of
    its files, one in the module cache or the toolchain by its path, which
    names a version. A package the go command lists with errors is named by
    them too: with the module's downloads done and the module cache
    read-only, they follow from the files the key covers. A program whose
    packages the go command does not all list has no key and is always
    analyzed. ``closures`` (a dict, when given) gets {(module, package): the
    import paths of the packages it loads} for each program the go command
    lists, with errors or not, unkeyed ones included; ``failing`` (a set, when given) gets the keyed programs
    that load with errors, whose failed runs are kept too."""
    root = Path(root).resolve()
    environment = environment if environment is not None else _environment(go)
    try:
        settings = subprocess.run(
            [
                go,
                "env",
                "GOVERSION",
                "GOROOT",
                "GOMODCACHE",
                "GOOS",
                "GOARCH",
                "CGO_ENABLED",
            ],
            capture_output=True,
            text=True,
            env=environment,
            timeout=60,
            check=True,
        ).stdout.split("\n")
        tool = _file_digest(binary)
    except (OSError, subprocess.SubprocessError):
        return {}
    goroot, modcache = Path(settings[1]), Path(settings[2])
    common = [str(RESULTS_VERSION), tool, settings[0], *settings[3:6], "-tags="]
    if overlaid:
        common.append(f"overlay={overlaid}")
    directories = {}

    def identity(directory):
        if directory not in directories:
            path = Path(directory)
            for base, kind in ((modcache, "mod"), (goroot, "std")):
                if path.is_relative_to(base):
                    directories[directory] = (
                        f"{kind}:{path.relative_to(base).as_posix()}"
                    )
                    break
            else:
                where = _relative(root, path) or str(path)
                directories[directory] = f"src:{where}:{_directory_digest(path)}"
        return directories[directory]

    keys = {}
    for module in sorted(packages):
        names = ["./" + p if p != "." else "." for p in packages[module]]
        command = module_go(go, root, module)
        try:
            listed = subprocess.run(
                [
                    command,
                    "list",
                    "-e",
                    "-deps",
                    "-test",
                    "-tags=",
                    "-f",
                    '{{.ImportPath}}\t{{.ForTest}}\t{{.Dir}}\t{{join .Deps ","}}'
                    '\t{{if .Error}}\x1f{{printf "%q" .Error.Err}}{{end}}'
                    '{{range .DepsErrors}}\x1f{{printf "%q" .Err}}{{end}}',
                    "--",
                    *names,
                ],
                cwd=root / module,
                capture_output=True,
                text=True,
                env=_module_settings(environment, root, module, modfiles or {}, go),
                timeout=600,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        entries, by_directory = {}, {}
        for line in listed.splitlines():
            fields = line.split("\t")
            if len(fields) != 5:
                continue
            path, for_test, directory, deps, error = fields
            # The go command lists a package's errors in no fixed order.
            errors = "\t".join(sorted(set(error.split("\x1f")) - {""}))
            entries[path] = (for_test, directory, deps.split(","), errors)
            if not for_test and not path.endswith(".test") and directory:
                by_directory[os.path.normpath(directory)] = path
        for package in packages[module]:
            path = by_directory.get(os.path.normpath(root / module / package))
            if path is None:
                continue
            roots = [
                name
                for name, (for_test, _, _, _) in entries.items()
                if name in (path, path + ".test") or for_test == path
            ]
            closure = set(roots)
            for name in roots:
                closure.update(d for d in entries[name][2] if d)
            if any(n not in entries for n in closure):
                # Not keyed, but batched still: a program that fails to load
                # fails alone in its batch, without a run of its own loading
                # again what the module's programs share.
                if closures is not None:
                    closures[(module, package)] = frozenset(closure)
                continue
            errored = any(entries[n][3] for n in closure)
            # A package the go command could not find has no directory.
            listing = sorted(
                f"{name}\t{identity(entries[name][1]) if entries[name][1] else ''}"
                + (f"\terrors\t{entries[name][3]}" if entries[name][3] else "")
                for name in closure
            )
            digest = hashlib.sha256()
            toolchain = [] if command == go else [command]
            for part in [*common, *toolchain, module, package, *listing]:
                digest.update(part.encode() + b"\0")
            keys[(module, package)] = digest.hexdigest()
            if errored and failing is not None:
                failing.add((module, package))
            # A program that fails to load is batched too: it fails alone in
            # its batch, without a run of its own loading again what the
            # module's programs share.
            if closures is not None:
                closures[(module, package)] = frozenset(closure)
    return keys


def _results_path(key):
    return cache_directory() / "gocallgraph-results" / key[:2] / f"{key}.json"


def _cached(key):
    """The run of a program analyzed before with these inputs, or None."""
    if key is None:
        return None
    try:
        rows = json.loads(_results_path(key).read_text())
        if isinstance(rows, dict):
            return int(rows["status"]), set(), str(rows["errors"]), False
        return 0, {DynamicCall(*row) for row in rows}, "", False
    except (OSError, ValueError, TypeError):
        return None


def _store(key, edges):
    _write_result(key, sorted(tuple(vars(e).values()) for e in edges))


def _store_failure(key, status, errors):
    _write_result(key, {"status": status, "errors": errors})


def _write_result(key, value):
    if key is None:
        return
    path = _results_path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(value))
        os.replace(temporary, path)
    except OSError:
        pass


def _first_to_go():
    """Have the kernel stop this call graph program first when memory runs
    out, before the analysis that runs it (oom_score_adj 1000); a killed
    program runs again alone. The program also ends with the process that
    started it (``_end_with_parent``)."""
    try:
        with open("/proc/self/oom_score_adj", "w") as adjust:
            adjust.write("1000")
    except OSError:
        pass
    _end_with_parent()


# PR_SET_PDEATHSIG: the signal Linux sends a process when the thread that
# started it ends. prctl is looked up here, not in the forked child, where
# loading a library could wait on a lock another thread held at the fork.
_PR_SET_PDEATHSIG = 1
try:
    import ctypes

    _PRCTL = ctypes.CDLL(None, use_errno=True).prctl
except (ImportError, OSError, AttributeError):
    _PRCTL = None


def _end_with_parent():
    """In a child about to run a program: have Linux kill it when the
    thread that started it ends (its process killed or stopped), so a
    stopped analysis leaves no program behind; nothing elsewhere. Each
    starting thread waits for its program, so it ends only with its
    process."""
    if _PRCTL is None or not sys.platform.startswith("linux"):
        return
    parent = os.getppid()
    if _PRCTL(_PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0) != 0:
        return
    if os.getppid() != parent:  # the parent ended before the signal was set
        os._exit(1)


def _exit_with(parent, interval=1.0):
    """Watch, in a thread, for process ``parent`` ending (this process
    then has another parent) and end this process at once: an early call
    graph whose analysis was stopped or killed would otherwise keep
    starting programs for no one. Its running programs end with it
    (``_end_with_parent``)."""
    import threading
    import time

    def watch():
        while os.getppid() == parent:
            time.sleep(interval)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def _relative(root, path):
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except ValueError:
        return None


def _bound(result, calls):
    """(site id, declaration id, call) for each dynamic call whose site is a
    parsed call site (its callee's last name ends at the opening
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
                yield site, d.id, call


def bind_dynamic_calls(result, calls):
    """{call site id: sorted declaration ids} for the dynamic calls whose
    site is a parsed call site and whose callee a parsed declaration
    (``_bound``)."""
    targets = defaultdict(set)
    for site, declaration, _ in _bound(result, calls):
        targets[site].add(declaration)
    return {site: tuple(sorted(ids)) for site, ids in sorted(targets.items())}


def literal_calls(result, calls):
    """{call site id: sorted (declaration id, first line, last line)} for
    the dynamic calls that run a function literal: the declaration the
    literal is written in (the innermost parsed function or method holding
    it) and the lines the literal spans there (last line 0 where the call
    graph did not say). A literal has no
    declaration of its own (the call graph names it ``Outer$1``); its code is
    part of the declaration that holds it, as the graph records it, so a call
    running it runs code of that declaration. Literals outside every
    declaration (a package-level variable) give none."""
    sites = {}
    for site in result.call_sites:
        if site.callee_at is None or not site.file.endswith(".go"):
            continue
        line, column = site.callee_at
        name = site.callee.rsplit(".", 1)[-1].encode("utf-8")
        sites[(site.file, line, column + len(name))] = site.id
    by_file = defaultdict(list)
    for d in result.definitions:
        if d.kind in {"Function", "Method"} and d.file.endswith(".go"):
            by_file[d.file].append(d)
    found = defaultdict(set)
    for call in calls:
        if "$" not in call.callee_name:
            continue
        site = sites.get((call.file, call.line, call.lparen))
        if site is None:
            continue
        at = (call.callee_line, call.callee_column)
        holding = [
            d
            for d in by_file.get(call.callee_file, ())
            if (d.line, d.column) <= at <= (d.end_line, d.end_column)
        ]
        if holding:
            inner = max(holding, key=lambda d: (d.line, d.column))
            found[site].add((inner.id, call.callee_line, call.callee_end_line))
    return {site: tuple(sorted(held)) for site, held in sorted(found.items())}


def dynamic_call_instances(result, calls):
    """{(call site id, declaration id): sorted "caller|callee" pairs} of the
    type arguments each bound dynamic call runs with, for the calls made in
    or into generic code. One declaration of generic code runs as many
    instantiations; a call it makes through an interface reaches, in each
    instantiation, only the implementations of that instantiation's types.
    Calls between functions that are not generic have none."""
    pairs = defaultdict(set)
    for site, declaration, call in _bound(result, calls):
        if call.caller_args or call.callee_args:
            pairs[(site, declaration)].add(f"{call.caller_args}|{call.callee_args}")
    return {key: sorted(found) for key, found in sorted(pairs.items())}


# Early start. Each program runs in the room the analysis leaves, and the
# analysis grows as it parses, indexes and binds: started from its call
# sites, after all that, the programs of a large Go monorepo ran one at a
# time beside it (coder: 375 packages, one 4 to 6 GB program at a time beside
# an 8 to 12 GB analysis on a 15 GB machine, 7 hours). The programs depend
# only on the workspace's Go packages, so a run starts them in a process of
# its own before anything else, beside its indexers, and waits for them
# before it ingests the indexes and grows; the call graph stage takes the
# result.
_EARLY = {}  # resolved root: (pid of the starting process, Popen, packages, output)


def workspace_packages(root, include=("*",), exclude=()):
    """{module directory: package directories}, as ``dynamic_calls`` takes
    them, of the Go files ``analyze_repository`` would read in ``root``
    (``include``/``exclude`` glob patterns over workspace-relative paths):
    each go.mod's directory a module, each directory of .go files outside
    ``testdata`` a package of the innermost module above it."""

    from deepthought.common.walk import kept_directories

    root = Path(root)
    modules, directories = [], set()
    for directory, names, files in os.walk(root, followlinks=False):
        names[:] = kept_directories(directory, names)
        for name in files:
            if name != "go.mod" and not name.endswith(".go"):
                continue
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if not matches_any(relative, include) or matches_any(relative, exclude):
                continue
            parent = os.path.dirname(relative)
            if name == "go.mod":
                modules.append(parent)
            else:
                directories.add(parent)
    packages = {module: set() for module in modules}
    for directory in directories:
        module = max(
            (m for m in modules if m == "" or (directory + "/").startswith(m + "/")),
            key=len,
            default=None,
        )
        if module is not None and "testdata" not in directory.split("/"):
            packages[module].add(os.path.relpath(directory or ".", module or "."))
    return {m: sorted(p) for m, p in sorted(packages.items()) if p}


def start_early(root, include=("*",), exclude=(), scratch=None):
    """Start the call graph of ``root``'s Go packages in a process of its
    own, once per root; nothing without Go modules or the tool."""
    import tempfile

    root = Path(root).resolve()
    if str(root) in _EARLY:
        return
    packages = workspace_packages(root, include, exclude)
    if not packages:
        return
    try:
        binary = locate_go_callgraph()
    except GoCallgraphUnavailable:
        return
    handle, output = tempfile.mkstemp(
        prefix="deepthought-callgraph-", suffix=".json", dir=scratch
    )
    os.close(handle)
    # The process sees the heavy programs this one runs beside it.
    heavy_programs_directory()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "deepthought.analysis.adapters.languages.go.callgraph",
            str(root),
            output,
            str(binary),
            str(os.getpid()),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        text=True,
    )
    process.stdin.write(json.dumps(packages))
    process.stdin.close()
    _EARLY[str(root)] = (os.getpid(), process, packages, output)
    # Processes forked from this one may still read the output after this
    # one has: it goes when this process ends.
    atexit.register(_remove_output, output)


def _remove_output(output):
    Path(output).unlink(missing_ok=True)


def early_call_graph_running(root):
    """Whether a call graph started early for ``root`` still runs."""
    entry = _EARLY.get(str(Path(root).resolve()))
    return entry is not None and _running(entry[1].pid)


def wait_early(root):
    """Wait for the early start of ``root``'s call graph, if one runs: a
    run that is about to grow (ingesting its indexes) lets the programs
    finish first, in the room it leaves them now."""
    import time

    entry = _EARLY.get(str(Path(root).resolve()))
    if entry is None:
        return
    starter, process, _, _ = entry
    if os.getpid() == starter:
        process.wait()
        return
    while _running(process.pid):
        time.sleep(1)


def early_result(root, packages):
    """(calls, failures, without_tests) the early start found for exactly ``packages`` of
    ``root``, waiting for it to finish; None when none was started for
    them, or it failed. A process forked from the one that started it
    waits too."""
    import time

    entry = _EARLY.get(str(Path(root).resolve()))
    if entry is None:
        return None
    starter, process, started, output = entry
    try:
        if os.getpid() == starter:
            status = process.wait()
        else:
            while _running(process.pid):
                time.sleep(1)
            status = 0
        if started != packages:
            return None
        text = Path(output).read_text()
        if status != 0 or not text:
            return None
        found = json.loads(text)
        _EARLY.pop(str(Path(root).resolve()), None)
        return (
            [DynamicCall(*row) for row in found["calls"]],
            found["failures"],
            found.get("without_tests", {}),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def analyzed_packages(result):
    """{module directory: [package directory relative to it]} of the Go
    modules of an analysis ``result`` (``engine.analyze_repository``): the
    directories of its Go files, named one by one, since ``./...`` skips
    directories starting with "_" or ".", which the go tool still builds
    when named (chi's _examples)."""
    modules = sorted(
        posixpath.dirname(p.file)
        for p in result.packages
        if p.kind == "module" and p.file.endswith("go.mod")
    )
    packages = {module: set() for module in modules}
    for coverage in result.coverage:
        if coverage.language != "go" or not coverage.file.endswith(".go"):
            continue
        directory = posixpath.dirname(coverage.file)
        module = max(
            (m for m in modules if m == "" or (directory + "/").startswith(m + "/")),
            key=len,
            default=None,
        )
        if module is not None and "testdata" not in directory.split("/"):
            packages[module].add(posixpath.relpath(directory or ".", module or "."))
    return {m: sorted(p) for m, p in packages.items() if p}


def analyzed_calls(result, root, packages=None):
    """(calls, failures, without_tests) of the Go packages of an analysis
    ``result`` (``analyzed_packages``): the early start's when it ran for
    them, else a run (its programs' edges come from the cache when an
    earlier run analyzed the same inputs). Nothing without Go modules; the
    tool is required where there are any."""
    if packages is None:
        packages = analyzed_packages(result)
    if not packages:
        return [], {}, {}
    key = _analyzed_key(result, root, packages)
    found = _ANALYZED.get(key)
    if found is None:
        # The run started these programs before anything else, when it could.
        found = early_result(root, packages)
        if found is None:
            without_tests = {}
            calls, failures = dynamic_calls(
                root, packages, locate_go_callgraph(), without_tests=without_tests
            )
            found = calls, failures, without_tests
        _ANALYZED.clear()
        _ANALYZED[key] = found
    calls, failures, without_tests = found
    return list(calls), dict(failures), dict(without_tests)


# The last call graph this process found, by what decides it
# (``_analyzed_key``): the tools of one index that ask for the same Go
# packages of an unchanged tree (tree-sitter, then service-contracts) get
# it again instead of running every program a second time. The results
# cache of ``_dynamic_calls`` cannot stand in: a program whose packages do
# not all list cleanly has no key there and always runs.
_ANALYZED = {}


def _analyzed_key(result, root, packages):
    """What decides ``analyzed_calls``: the root, the packages, the bytes of
    every analyzed Go file and go.mod (their digests in ``result``), the
    bytes of each module's go.sum, go.work and go.work.sum, and the go
    command's environment."""
    root = Path(root).resolve()
    digest = hashlib.sha256()
    parts = [str(root), json.dumps(packages, sort_keys=True)]
    parts += sorted(
        f"{c.file}\t{c.digest}" for c in result.coverage if c.language == "go"
    )
    for module in sorted(packages):
        for name in ("go.sum", "go.work", "go.work.sum"):
            try:
                content = (root / module / name).read_bytes()
            except OSError:
                content = None
            parts.append(
                f"{module}/{name}\t"
                + ("-" if content is None else hashlib.sha256(content).hexdigest())
            )
    parts += sorted(
        f"{name}={value}"
        for name, value in os.environ.items()
        if name.startswith("GO") or name in ("PATH", "CGO_ENABLED")
    )
    for part in parts:
        digest.update(part.encode() + b"\0")
    return digest.hexdigest()


def _running(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def _main(argv):
    root, output, binary, parent = argv
    _exit_with(int(parent))
    packages = json.loads(sys.stdin.read())
    without_tests = {}
    calls, failures = dynamic_calls(root, packages, binary, without_tests=without_tests)
    Path(output).write_text(
        json.dumps(
            {
                "calls": [list(vars(c).values()) for c in calls],
                "failures": failures,
                "without_tests": without_tests,
            }
        )
    )


if __name__ == "__main__":
    _main(sys.argv[1:])
