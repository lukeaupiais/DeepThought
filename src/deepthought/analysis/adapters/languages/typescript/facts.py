"""String values of JavaScript/TypeScript names from the TypeScript compiler.

``native/tsfacts/main.js`` builds the repository's programs with the TypeScript
compiler (one per tsconfig.json or jsconfig.json, which the compiler parses
with ``extends``, ``paths`` and ``baseUrl``, and one inferred program for the
other files) and prints, for each name or member access in the analyzed
files, the string value the checker resolves it to: an enum member's
constant, a const's initializer, a property of a const object literal, or a
single string literal type, through imports, re-exports, path aliases and
namespace imports. Module resolution, enum evaluation and symbol lookup are
the compiler's.

The compiler is a required dependency: ``typescript`` at the pinned
``TYPESCRIPT_VERSION`` is installed with npm into the cache directory on
first use (or taken from ``DEEPTHOUGHT_TYPESCRIPT``, a path to its package
directory), and Node.js is ``node`` on ``PATH`` (or ``DEEPTHOUGHT_NODE``).
Without them ``collect`` raises ``TypeScriptMissing``. Nothing of the
analyzed repository is built or run.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import resources
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading

from deepthought.common.cache import cache_directory

from .callgraph import run_node

TYPESCRIPT_VERSION = "5.9.3"


class TypeRef(tuple):
    """A repository declaration a written type names: (file, name, line,
    column), unpacked as the tuple it is. ``of`` is (file, name, line,
    position) of the repository's generic type whose type argument it is
    written as (``ApiResponse<Item>``: Item's is ApiResponse's at 0), else
    None. ``inner`` names the members of the inline object types it is
    written inside, outermost first (``credits: {cast: Cast[]}``: Cast's is
    ("cast",)). Equality and hashing are the tuple's."""

    of = None
    inner = ()

    def __new__(cls, values, of=None, inner=()):
        made = super().__new__(cls, values)
        made.of = of
        made.inner = tuple(inner)
        return made

    def __reduce__(self):
        return (TypeRef, (tuple(self), self.of, self.inner))


def _type_ref(entry):
    """The TypeRef of a declaration entry of tsfacts."""
    of = entry.get("of")
    return TypeRef(
        (entry["file"], entry["name"], entry["line"], entry["column"]),
        None if of is None else (of["file"], of["name"], of["line"], of["at"]),
        entry.get("inner") or (),
    )


@dataclass(frozen=True)
class ShapeKey:
    """A key of an object literal: its name and place, and the shape of the
    literal its value is written as, else the repository's declarations of
    the types its value carries."""

    name: str
    line: int
    column: int
    shape: "Shape | None"
    types: tuple


@dataclass(frozen=True)
class Shape:
    """An object literal no written type names, at ``file`` ``line``
    (1-based) and ``column`` (UTF-8 bytes): its keys, and the types of what
    it spreads beside them."""

    file: str
    line: int
    column: int
    keys: tuple
    spreads: tuple


def _shape(entry):
    """The Shape of a shape entry of tsfacts."""
    return Shape(
        entry["file"],
        entry["line"],
        entry["column"],
        tuple(
            ShapeKey(
                k["name"],
                k["line"],
                k["column"],
                _shape(k["shape"]) if k.get("shape") else None,
                tuple(_type_ref(t) for t in k.get("types") or ()),
            )
            for k in entry["keys"]
        ),
        tuple(_type_ref(t) for t in entry.get("spreads") or ()),
    )


class TypeScriptMissing(RuntimeError):
    """Node.js or the TypeScript compiler is not available."""


@dataclass
class TsFacts:
    # {file: {(start byte, end byte): value}}; a tuple of the string
    # literals a name holds where the checker narrowed it to several.
    values: dict = field(default_factory=dict)
    # {file: {(start byte, end byte): (variable, fallback or None)}}: names,
    # member accesses and calls whose value an environment variable gives
    # (a const or a getter of a config module reading process.env).
    environment: dict = field(default_factory=dict)
    programs: dict = field(default_factory=dict)  # file -> tsconfig ("" inferred)
    modules: dict = field(default_factory=dict)  # (file, specifier) -> file
    failures: dict = field(default_factory=dict)  # file -> names not resolved
    # Files no compiler run could read (Node's heap or time ran out), and
    # why (``_collect_runs``): they have no facts.
    unread_files: tuple = ()
    unread_reasons: tuple = ()
    rejected_configs: list = field(default_factory=list)
    # {file: {(start byte, end byte): ((file, name, line, column), ...)}}: the
    # repository's declarations of the named types a parameter or return
    # type written on a decorated method carries.
    types: dict = field(default_factory=dict)
    # {file: {(start byte, end byte): names}}: the names written in such a
    # type that the compiler resolves to no declaration.
    unresolved_types: dict = field(default_factory=dict)
    # {file: {(start byte, end byte): Shape}}: the object literal a value
    # sent or read is written as, where no written type names it.
    shapes: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a call: Shape}}: the fields code
    # reads off the value of a call the compiler types as any (an untyped
    # reply), each key at its first read.
    read_shapes: dict = field(default_factory=dict)
    # {(file, line, column) of a function's name: [Shape]}: those reads
    # at the calls of the function the compiler resolves.
    read_callees: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a function: ((file, name, line,
    # column), ...)}}: the repository's declarations of the named types a
    # function returns, by its written return type, else the types its
    # return statements cast their value to.
    returns: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a function: ((file, name, line,
    # column), ...)}}: the repository's declarations of the named types its
    # parameters' written types name.
    takes: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a call: ((file, name, line, column),
    # ...)}}: the repository's declarations of the named types a call's
    # type arguments name (``get<Order>(url)``).
    typed_calls: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a call: (((file, name, line,
    # column), ...), ...)}}: the same declarations for each of a call's
    # type arguments, by position.
    typed_args: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a call: index}}: the position of
    # the type argument a typed call's function returns, when its written
    # return type is one of its own type parameters.
    typed_replies: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a call: ((wrapped, (((start byte,
    # end byte) of a function or class, index, of), ...)) or None, ...)}}: by
    # position, the type parameters of a function or class around a call
    # that its type arguments are (``axios.get<T>(url)`` inside
    # ``get<T>(url)``) or are written with (``get<Page<T>>(url)``,
    # wrapped: the types ``typed_args`` names there are carried too; ``of``
    # is the generic type and position it sits in, as TypeRef.of).
    type_parameter_args: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a class: ((base file, start byte,
    # end byte), (("types", ((file, name, line, column), ...)) or
    # ("parameter", index), ...))}}: what a class gives each type parameter
    # of the generic repository class it extends, by position: the
    # declarations a type names, or one of its own type parameters.
    class_bases: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a function: index}}: a function
    # whose written return type is its own type parameter at that index,
    # also inside a Promise (``fetcher<T>(): Promise<T>``).
    return_parameters: dict = field(default_factory=dict)
    # {file: {(start byte, end byte) of a function: (((start byte, end
    # byte) of a function or class, index), ...)}}: the type parameters its
    # parameters are written as (``payload: CreateType``).
    takes_parameters: dict = field(default_factory=dict)
    # {(file, type name, line of the name): ((field name or None, line,
    # ((file, name, line, column), ...), unresolved), ...)}: the fields of
    # a class, interface or object type alias and the repository's
    # declarations of the named types each carries; None names the classes
    # and interfaces it extends or implements.
    fields: dict = field(default_factory=dict)
    # {(file, type name, line of the name): {(field name, line): (index,
    # ...)}}: the fields written with the declaration's own type parameters
    # (``items: T[]``), and which.
    field_parameters: dict = field(default_factory=dict)
    # [(file, {generator, ...})]: the protobuf types generated code
    # declares (``protoFacts`` in native/tsfacts/main.js).
    protos: list = field(default_factory=list)
    # {file: {(start byte, end byte): (file, line)}}: members written there
    # that another file declares by assignment (CommonJS ``exports.name =
    # ...``), with the line of that assignment.
    assigned: dict = field(default_factory=dict)
    # {file: {(start byte, end byte): Setting}}: reads of a configuration
    # package's setting by key path (node-config, convict).
    settings: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Setting:
    """A read of a configuration package's setting: ``package`` "config"
    (node-config, whose documents give the value), "convict", whose
    schema gives ``variable`` (its env) and ``fallback`` (its default),
    in the file ``declared``, or "@nestjs/config" (ConfigService.get), whose
    registerAs factory gives them the same way (``declared`` None for a
    key that is an environment variable's name)."""

    package: str
    key: str
    variable: str = None
    fallback: str = None
    declared: str = None


def node():
    found = os.environ.get("DEEPTHOUGHT_NODE") or shutil.which("node")
    if not found:
        raise TypeScriptMissing("Node.js is required to read JavaScript/TypeScript")
    return found


def typescript(timeout=600):
    """The directory of the pinned typescript package, installed with npm
    into the cache directory when missing."""
    configured = os.environ.get("DEEPTHOUGHT_TYPESCRIPT")
    if configured:
        return Path(configured)
    prefix = cache_directory() / f"typescript-{TYPESCRIPT_VERSION}"
    package = prefix / "node_modules" / "typescript"
    if (package / "package.json").is_file():
        return package
    npm = shutil.which("npm")
    if npm is None:
        raise TypeScriptMissing("npm is required to install the TypeScript compiler")
    prefix.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                npm,
                "install",
                "--prefix",
                str(prefix),
                "--no-save",
                "--no-audit",
                "--no-fund",
                "--ignore-scripts",
                f"typescript@{TYPESCRIPT_VERSION}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise TypeScriptMissing(
            f"could not install typescript@{TYPESCRIPT_VERSION}: {error}"
        ) from error
    if not (package / "package.json").is_file():
        raise TypeScriptMissing(f"typescript@{TYPESCRIPT_VERSION} was not installed")
    return package


def collect(
    root,
    files,
    defines=(),
    *,
    timeout=1800,
    unbuilt=None,
    stand_ins=None,
    sent_members=None,
):
    """TsFacts of the JavaScript/TypeScript ``files`` (relative paths) of
    ``root``; ``defines`` is [(directory, {global: string value})] of the
    globals a build defines (``script_constants.angular_defines``);
    ``stand_ins`` is {relative path: configuration} read in place of
    missing configurations the repository's configs extend;
    ``sent_members`` is {"methods": [...], "properties": [...]} of the
    members whose first argument, or assigned value, is typed as a value
    sent (a router library's reply object's ``json(body)``)."""
    facts = TsFacts()
    files = sorted(files)
    if not files:
        return facts
    arguments = [
        json.dumps([[d, dict(v)] for d, v in defines]),
        json.dumps(unbuilt or {}),
        json.dumps(stand_ins or {}),
        json.dumps(sent_members or {}),
    ]
    lines, unread = _collect_runs(root, files, arguments, timeout)
    facts.unread_files = tuple(sorted(unread))
    facts.unread_reasons = tuple(sorted(set(unread.values())))
    # Runs over parts of the files each print their programs' facts (the
    # configurations rejected, a file's program) once.
    for line in dict.fromkeys(lines):
        item = json.loads(line)
        if "proto" in item:
            facts.protos.append((item["file"], item["proto"]))
            continue
        if "error" in item:
            facts.rejected_configs.append(item["error"])
        elif "failures" in item:
            facts.failures[item["file"]] = item["failures"]
        elif "module" in item:
            facts.modules[(item["file"], item["module"])] = item["resolved"]
        elif "fields" in item:
            held = {
                (f["name"], f["line"]): tuple(f["parameters"])
                for f in item["fields"]
                if f.get("parameters")
            }
            if held:
                facts.field_parameters[(item["file"], item["name"], item["line"])] = (
                    held
                )
            facts.fields[(item["file"], item["name"], item["line"])] = tuple(
                (
                    f["name"],
                    f["line"],
                    tuple(_type_ref(t) for t in f["types"]),
                    f["unresolved"],
                )
                for f in item["fields"]
            )
        elif "read_shape" in item:
            facts.read_shapes.setdefault(item["file"], {})[
                (item["read_shape"]["start"], item["read_shape"]["end"])
            ] = _shape(item["shape"])
            callee = item["shape"].get("callee")
            if callee:
                facts.read_callees.setdefault(
                    (callee["file"], callee["line"], callee["column"]), []
                ).append(_shape(item["shape"]))
        elif "typed_call" in item:
            facts.typed_calls.setdefault(item["file"], {})[
                (item["typed_call"]["start"], item["typed_call"]["end"])
            ] = tuple(_type_ref(t) for t in item["types"])
        elif "typed_args" in item:
            span = (item["typed_args"]["start"], item["typed_args"]["end"])
            if item.get("reply") is not None:
                facts.typed_replies.setdefault(item["file"], {})[span] = item["reply"]
            facts.typed_args.setdefault(item["file"], {})[span] = tuple(
                tuple(_type_ref(t) for t in types) for types in item["args"]
            )
        elif "type_parameter_args" in item:
            facts.type_parameter_args.setdefault(item["file"], {})[
                (
                    item["type_parameter_args"]["start"],
                    item["type_parameter_args"]["end"],
                )
            ] = tuple(
                None
                if p is None
                else (
                    p["wrapped"],
                    tuple(
                        (
                            (h["holder"]["start"], h["holder"]["end"]),
                            h["index"],
                            None
                            if "of" not in h
                            else (
                                h["of"]["file"],
                                h["of"]["name"],
                                h["of"]["line"],
                                h["of"]["at"],
                            ),
                        )
                        for h in p["held"]
                    ),
                )
                for p in item["parameters"]
            )
        elif "takes_parameters" in item:
            facts.takes_parameters.setdefault(item["file"], {})[
                (item["takes_parameters"]["start"], item["takes_parameters"]["end"])
            ] = tuple(
                ((p["holder"]["start"], p["holder"]["end"]), p["index"])
                for p in item["parameters"]
            )
        elif "return_parameter" in item:
            facts.return_parameters.setdefault(item["file"], {})[
                (item["return_parameter"]["start"], item["return_parameter"]["end"])
            ] = item["index"]
        elif "class_base" in item:
            base = item["base"]
            facts.class_bases.setdefault(item["file"], {})[
                (item["class_base"]["start"], item["class_base"]["end"])
            ] = (
                (base["class"]["file"], base["class"]["start"], base["class"]["end"]),
                tuple(
                    ("parameter", a["parameter"])
                    if "parameter" in a
                    else (
                        "types",
                        tuple(_type_ref(t) for t in a["types"]),
                    )
                    for a in base["args"]
                ),
            )
        elif "takes" in item:
            facts.takes.setdefault(item["file"], {})[
                (item["takes"]["start"], item["takes"]["end"])
            ] = tuple(_type_ref(t) for t in item["types"])
        elif "returns" in item:
            facts.returns.setdefault(item["file"], {})[
                (item["returns"]["start"], item["returns"]["end"])
            ] = tuple(_type_ref(t) for t in item["types"])
        elif "types" in item:
            if item.get("unresolved"):
                facts.unresolved_types.setdefault(item["file"], {})[
                    (item["start"], item["end"])
                ] = item["unresolved"]
            facts.types.setdefault(item["file"], {})[(item["start"], item["end"])] = (
                tuple(_type_ref(t) for t in item["types"])
            )
            if item.get("shape"):
                facts.shapes.setdefault(item["file"], {})[
                    (item["start"], item["end"])
                ] = _shape(item["shape"])
        elif "assigned" in item:
            facts.assigned.setdefault(item["file"], {})[
                (item["start"], item["end"])
            ] = (
                item["assigned"]["file"],
                item["assigned"]["line"],
            )
        elif "setting" in item:
            facts.settings.setdefault(item["file"], {})[
                (item["start"], item["end"])
            ] = Setting(
                item["package"],
                item["setting"],
                item.get("variable"),
                item.get("fallback"),
                item.get("declared"),
            )
        elif "program" in item:
            facts.programs[item["file"]] = item["program"]
        elif "alternatives" in item:
            # The string literals the checker narrowed a name to: a tuple,
            # which a folder takes only where a value may be one of several
            # (``folding.alternatives_fold``).
            facts.values.setdefault(item["file"], {})[(item["start"], item["end"])] = (
                tuple(item["alternatives"])
            )
        elif "env" in item:
            facts.environment.setdefault(item["file"], {})[
                (item["start"], item["end"])
            ] = (item["env"], item.get("fallback"))
        else:
            facts.values.setdefault(item["file"], {})[(item["start"], item["end"])] = (
                item["value"]
            )
    return facts


def _collect_runs(root, files, arguments, timeout, depth=0, sized=False):
    """(the lines printed, {file: why no run read it}) of compiler runs over
    ``files``. A run that fails is run again with its heap sized to the
    memory free when it runs alone; one Node's heap still cannot hold (a
    large monorepo's programs) is split in halves, COLLECT_SPLITS times at
    most. The files no run holds, or whose run does not answer in
    ``timeout``, are left unread, so the facts of the other files still
    serve the analysis."""
    script = resources.files(__package__).joinpath("native/tsfacts/main.js")
    try:
        with resources.as_file(script) as path:
            run = run_node(
                [
                    node(),
                    str(path),
                    str(typescript()),
                    str(Path(root).resolve()),
                    *arguments,
                ],
                input="\n".join(files) + "\n",
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                sized=sized,
            )
        return [line for line in run.stdout.split("\n") if line], {}
    except (OSError, subprocess.SubprocessError) as error:
        timed_out = isinstance(error, subprocess.TimeoutExpired)
        if not sized and not timed_out:
            _LOG.warning(
                "TypeScript facts: the compiler run over %d files failed (%s); "
                "running it again alone, with a heap sized to the memory free",
                len(files),
                _why(error),
            )
            return _collect_runs(
                root, files, arguments, timeout, depth, sized=SHARED_HEAP_SHARE
            )
        split = depth < COLLECT_SPLITS and len(files) > 1 and not timed_out
        _LOG.warning(
            "TypeScript facts: the compiler run over %d files failed (%s); %s",
            len(files),
            _why(error),
            "running it in two halves" if split else "their facts are left out",
        )
        if not split:
            return [], {file: _cause(error) for file in files}
    middle = len(files) // 2
    lines, unread = [], {}
    for half in (files[:middle], files[middle:]):
        found, missed = _collect_runs(
            root, half, arguments, timeout, depth + 1, sized=sized
        )
        lines.extend(found)
        unread.update(missed)
    return lines, unread


def literal_members(root, files, *, timeout=1800):
    """[(file, line, character, end, (declaring file, alias, alias line,
    alias character, member name), whether it is the declaration)] of the names in ``files`` (relative
    paths of ``root``) that the checker resolves to a member of an object
    type literal an alias writes inside an intersection or union, and of
    those members' declarations (``literalMembers`` in
    native/tsfacts/main.js); the members the checker works out from an
    object literal (``derivedMembers``: {owner, file, line, character, end,
    name}); and the names resolving to such literal properties ({file,
    line, character, end, of: the property's {file, line, character}}); and
    the keys of object literals that name a member as a condition on it
    rather than a value for it (``conditionKeys``: {file, line, character,
    end}). Lines are 0-based and characters UTF-16, as SCIP counts them.

    Inside ``sharing_literal_members(files)`` the checker runs once, over
    all of those files, for every call asking for some of them; a call's
    files outside them (an index part's documents include the workspace
    files its files import) are read by a run over just those."""
    files = sorted(files)
    if not files:
        return [], [], [], []
    shared = _SHARED.get("session")
    if shared is not None and not shared["files"].isdisjoint(files):
        key = str(Path(root).resolve())
        with shared["lock"]:
            if shared["root"] is None:
                shared["root"] = key
                shared["covered"], shared["run"] = _shared_runs(
                    root, sorted(shared["files"]), timeout * SHARED_TIMEOUT_PARTS
                )
            # A part indexed in another tree (a copy without the files its
            # indexer crashed on) reads that tree itself.
            covered = shared["covered"] if shared["root"] == key else frozenset()
        wanted = set(files)
        if not covered.isdisjoint(wanted):
            rest = sorted(wanted - covered)
            more = _literal_members_run(root, rest, timeout) if rest else ([],) * 4
            return tuple(
                [value for visited, value in items if visited in wanted]
                + [value for _, value in extra]
                for items, extra in zip(shared["run"], more)
            )
    found, derived, reads, conditions = _literal_members_run(root, files, timeout)
    return (
        [value for _, value in found],
        [value for _, value in derived],
        [value for _, value in reads],
        [value for _, value in conditions],
    )


@contextmanager
def sharing_literal_members(files):
    """Within the block, ``literal_members`` calls asking for some of
    ``files`` (an index's parts) are answered from one checker run over all
    of them: each part's run built nearly the whole program again (minutes
    and gigabytes per part on a large workspace). Its results for a file do
    not depend on the other files it was asked for."""
    previous = _SHARED.get("session")
    _SHARED["session"] = {
        "files": frozenset(files),
        "root": None,
        "covered": frozenset(),
        "run": ([], [], [], []),
        "lock": threading.Lock(),
    }
    try:
        yield
    finally:
        _SHARED["session"] = previous


def _shared_runs(root, files, timeout, depth=0):
    """(the files read, ``_literal_members_run``'s lists for them) of runs
    over ``files``, each sized to the memory free when it runs alone; a run
    Node's heap or its time cannot hold is split in halves, SHARED_SPLITS
    times at most, and the files no run holds are left to each call."""
    try:
        return frozenset(files), _literal_members_run(
            root, files, timeout, sized=SHARED_HEAP_SHARE
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        split = depth < SHARED_SPLITS and len(files) > 1
        _LOG.warning(
            "TypeScript literal members: the run over %d files of the index "
            "failed (%s); %s",
            len(files),
            _why(error),
            "running it in two halves"
            if split
            else "each part runs the checker over its own of them",
        )
        if not split:
            return frozenset(), ([], [], [], [])
    middle = len(files) // 2
    covered, merged = frozenset(), ([], [], [], [])
    for half in (files[:middle], files[middle:]):
        read, lists = _shared_runs(root, half, timeout, depth + 1)
        covered |= read
        for into, items in zip(merged, lists):
            into.extend(items)
    return covered, merged


_SHARED = {}
# A shared run Node's heap cannot hold is split in halves this many times
# at most.
SHARED_SPLITS = 3
# A facts run (``collect``) Node's heap cannot hold is split in halves this
# many times at most: down to a 64th of the files.
COLLECT_SPLITS = 6
# The share of the free memory a shared run's heap gets: it runs alone
# (``callgraph.run_node``) while the analysis waits on it, so it may take
# more than Jelly's share. Over 1,930 files of a large workspace it needed
# about 8.5 GB, past 60% of a 15 GB machine's free memory.
SHARED_HEAP_SHARE = 0.85
# The run over all of an index's files may take as long as this many runs
# over one part.
SHARED_TIMEOUT_PARTS = 4
_LOG = logging.getLogger(__name__)


def _why(error):
    """What made a checker run fail, in one line, with the notes added to
    the error (the heap it had)."""
    notes = "".join(f"; {note}" for note in getattr(error, "__notes__", ()))
    return _cause(error) + notes


def _cause(error):
    if isinstance(error, subprocess.TimeoutExpired):
        return f"no answer in {error.timeout:.0f} s"
    printed = getattr(error, "stderr", None) or ""
    if "heap out of memory" in printed or "Reached heap limit" in printed:
        return "out of Node's heap"
    lines = [line for line in printed.splitlines() if line.strip()]
    return lines[-1][:300] if lines else f"{type(error).__name__}: {error}"


def _literal_members_run(root, files, timeout, sized=False):
    """``literal_members``' four lists from one checker run over ``files``,
    each item paired with the file the checker read it in."""
    files = sorted(files)
    if not files:
        return [], [], [], []
    script = resources.files(__package__).joinpath("native/tsfacts/main.js")
    with resources.as_file(script) as path:
        run = run_node(
            [node(), str(path), str(typescript()), str(Path(root).resolve())],
            input="\n".join(files) + "\n",
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            env={**os.environ, "TSFACTS_MODE": "literal-members"},
            sized=sized,
        )
    found, derived, reads, conditions = [], [], [], []
    for line in filter(None, run.stdout.split("\n")):
        item = json.loads(line)
        if "condition" in item:
            condition = {"file": item["file"], **item["condition"]}
            conditions.append((item["file"], condition))
            continue
        if "derived" in item:
            derived.append((item["file"], item["derived"]))
            continue
        if "derived_read" in item:
            reads.append((item["file"], {"file": item["file"], **item["derived_read"]}))
            continue
        member = item.get("member")
        if member is None:
            continue
        found.append(
            (
                item["file"],
                (
                    item["file"],
                    member["line"],
                    member["character"],
                    member["end"],
                    (
                        member["file"],
                        member["alias"],
                        member["aliasLine"],
                        member["aliasCharacter"],
                        member["name"],
                    ),
                    member["declares"],
                ),
            )
        )
    return found, derived, reads, conditions
