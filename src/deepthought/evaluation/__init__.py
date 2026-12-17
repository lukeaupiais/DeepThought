"""Public, offline tool evaluation; grading labels never enter actor contexts.

This file-handoff harness does not sandbox an agent or authenticate usage. Callers
must isolate actor inputs from the scenario oracle and supply real usage receipts
when reporting model performance. Scripted controls validate the harness only.
"""

import asyncio
import atexit
import gc
import glob
import json
import logging
import math
import posixpath
import re
import shutil
import subprocess
import tempfile
import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from ..common.canonical_json import json_sha256

logger = logging.getLogger(__name__)

FACT_KEYS = ("file", "symbol", "kind", "line")
USAGE_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _digest(value):
    # Streamed: the digest of _json(value) without holding all of its text.
    return json_sha256(value, ensure_ascii=False, allow_nan=False)


def _relative(value):
    return (
        isinstance(value, str)
        and bool(value)
        and "\\" not in value
        and "\0" not in value
        and not PurePosixPath(value).is_absolute()
        and not re.match(r"^[A-Za-z]:", value)
        and all(p not in {"", ".", ".."} for p in value.split("/"))
        and not any(c in value for c in "*?")
    )


def _patterns(files):
    """Selection patterns that match exactly the manifest's paths: brackets in
    a path (``pages/[id]/index.tsx``) are literal, not a character class."""
    return [glob.escape(name) for name in files]


def _fact(value):
    if not isinstance(value, dict) or set(value) != set(FACT_KEYS):
        raise ValueError("Claims require exactly file, symbol, kind and line")
    if not _relative(value["file"]):
        raise ValueError("Claim file must be a canonical relative path")
    if any(
        not isinstance(value[k], str) or not value[k].strip()
        for k in ("symbol", "kind")
    ):
        raise ValueError("Claim symbol and kind must be nonempty strings")
    if type(value["line"]) is not int or value["line"] < 1:
        raise ValueError("Claim line must be a positive integer")
    return tuple(value[k] for k in FACT_KEYS)


@dataclass(frozen=True)
class Grader:
    """Trusted code registered by the harness owner, never loaded from a pack."""

    validate_expected: object
    score: object
    instructions: str


_GRADERS = {}


def register_grader(name, grader):
    """Register a versioned grader; scenario JSON cannot execute/import code."""
    if not isinstance(name, str) or not name.strip() or name in _GRADERS:
        raise ValueError("Invalid or duplicate grader identity")
    if (
        not isinstance(grader, Grader)
        or not callable(grader.validate_expected)
        or not callable(grader.score)
        or not isinstance(grader.instructions, str)
        or not grader.instructions.strip()
    ):
        raise ValueError("Grader requires validation, scoring and actor instructions")
    _GRADERS[name] = grader


def _grader(scenario):
    name = scenario.get("grader", "declarations-v1")
    if not isinstance(name, str) or name not in _GRADERS:
        raise ValueError("Unknown trusted grader")
    return _GRADERS[name]


def _validate_declarations(value):
    facts = [_fact(row) for row in value["expected"]]
    if len(set(facts)) != len(facts):
        raise ValueError("Duplicate expected facts")
    if any(row[0] not in value["source"]["files"] for row in facts):
        raise ValueError("Expected facts must reference manifest files")


def load_scenario(path):
    """Load a reviewed JSON scenario pack, without executing code or fetching data."""
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > 1_000_000:
        raise ValueError("Scenario must be a regular JSON file <=1MB")
    return validate_scenario(json.loads(p.read_text()))


def validate_scenario(value):
    required = {
        "schema_version",
        "id",
        "tool",
        "task",
        "languages",
        "source",
        "expected",
    }
    if not isinstance(value, dict) or not required <= set(value):
        raise ValueError("Invalid scenario fields")
    if set(value) - required - {"metadata", "grader"}:
        raise ValueError("Unknown scenario fields")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("Unsupported scenario version")
    for key in ("id", "tool", "task"):
        if not isinstance(value[key], str) or not value[key].strip():
            raise ValueError("Scenario identifiers and task must be nonempty")
    langs = value["languages"]
    if (
        not isinstance(langs, list)
        or not langs
        or any(not isinstance(x, str) or not x for x in langs)
        or len(set(langs)) != len(langs)
    ):
        raise ValueError("Scenario languages must be unique strings")
    source = value["source"]
    if not isinstance(source, dict) or not {"kind", "files"} <= set(source):
        raise ValueError("Invalid source manifest")
    if set(source) - {"kind", "files", "repository", "revision"}:
        raise ValueError("Unknown source manifest fields")
    if source["kind"] not in {"synthetic", "public_repository"}:
        raise ValueError("Only synthetic or explicitly public sources are supported")
    if source["kind"] == "public_repository":
        if not re.fullmatch(
            r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?",
            source.get("repository", ""),
        ):
            raise ValueError("Public source requires a credential-free GitHub URL")
        if not re.fullmatch(r"[0-9a-f]{40}", source.get("revision", "")):
            raise ValueError("Public source requires a full pinned revision")
    files = source["files"]
    if not isinstance(files, dict) or not files or len(files) > 10_000:
        raise ValueError("Scenario needs a bounded nonempty source manifest")
    for name, digest in files.items():
        if (
            not _relative(name)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise ValueError("Invalid source path or SHA256")
    if not isinstance(value["expected"], list) or not value["expected"]:
        raise ValueError("Independent expected facts must be nonempty")
    _grader(value).validate_expected(value)
    if "metadata" in value and not isinstance(value["metadata"], dict):
        raise ValueError("Metadata must be an object")
    _json(value)
    return deepcopy(value)


def _verify_source(scenario, workspace):
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Workspace must be an existing directory")
    source_bytes = 0
    for name, expected in scenario["source"]["files"].items():
        path = root
        for part in name.split("/"):
            path = path / part
            if path.is_symlink():
                raise ValueError("Manifest source paths cannot contain symlinks")
        if not path.is_file() or path.stat().st_size > 4_000_000:
            raise ValueError("Manifest source file missing or over4MB")
        with path.open("rb") as stream:
            content = stream.read(4_000_001)
        source_bytes += len(content)
        if len(content) > 4_000_000 or source_bytes > 100_000_000:
            raise ValueError("Selected source exceeds file or100MB aggregate budget")
        if sha256(content).hexdigest() != expected:
            raise ValueError("Source fingerprint mismatch: " + name)
    revision = None
    if scenario["source"]["kind"] == "public_repository":

        def git(*args, binary=False):
            result = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), *args],
                check=True,
                capture_output=True,
                text=not binary,
                timeout=10,
            )
            return result.stdout if binary else result.stdout.strip()

        try:
            if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
                raise ValueError("Public workspace must be the repository root")
            revision = git("rev-parse", "--verify", "HEAD")
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Cannot verify public checkout revision") from exc
        if revision != scenario["source"]["revision"]:
            raise ValueError("Public checkout revision differs from pinned scenario")
        try:
            _verify_committed(root, revision, scenario["source"]["files"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(
                "Selected public file is not a blob in the pinned commit"
            ) from exc
    return {
        "workspace": str(root),
        "files_sha256": _digest(scenario["source"]["files"]),
        "revision": revision,
    }


def _verify_committed(root, revision, files):
    """Check each manifest file's bytes against the blob the pinned commit
    holds, through one ``git cat-file --batch`` (one process for the whole
    manifest instead of two per file). Raises ValueError for a budget or
    byte mismatch and SubprocessError when a name is not a blob there."""
    names = list(files)
    if any("\n" in name for name in names):
        # The batch protocol is line based: such a name cannot be asked.
        raise subprocess.SubprocessError("Manifest name holds a line break")
    process = subprocess.Popen(
        ["git", "--no-optional-locks", "-C", str(root), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    asked = "".join(revision + ":" + name + "\n" for name in names).encode()
    writer = threading.Thread(target=_write_all, args=(process.stdin, asked))
    writer.start()
    try:
        committed_bytes = 0
        for name in names:
            header = process.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise subprocess.SubprocessError("Not a blob: " + name)
            size = int(header[2])
            committed_bytes += size
            if size > 4_000_000 or committed_bytes > 100_000_000:
                raise ValueError("Pinned source exceeds file or aggregate budget")
            content = process.stdout.read(size)
            process.stdout.read(1)  # the line break after each object
            if len(content) != size or sha256(content).hexdigest() != files[name]:
                raise ValueError(
                    "Public source bytes differ from pinned commit: " + name
                )
    finally:
        process.kill()
        writer.join()
        process.stdout.close()
        process.wait()


def _write_all(stream, data):
    try:
        stream.write(data)
        stream.close()
    except (BrokenPipeError, ValueError):
        pass  # The reader stopped early; it reports why.


def _tool_access(value):
    """Validate descriptive JSON only; never launch its command or import code."""
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("command"), str)
        or not value["command"].strip()
        or not isinstance(value.get("help"), str)
        or not value["help"].strip()
    ):
        raise ValueError("Tool access requires nonempty command and help strings")
    if len(_json(value).encode("utf-8")) > 32_768:
        raise ValueError("Tool access descriptor exceeds 32768 bytes")
    return deepcopy(value)


def _index_scip(scenario, workspace, directory, repository):
    """Run the pinned SCIP indexers for a scenario's languages and return the
    receipt of each run and the ingested indexes. A scenario file left
    without an index by a missing, failing or wrong-version indexer stops
    the preparation."""
    from deepthought.analysis.tools.scip.indexers import required_indexes

    report, indexes = required_indexes(
        workspace,
        directory,
        scenario["languages"],
        repository,
        selected=scenario["source"]["files"],
    )
    if report is None:
        return None, []
    receipts = {
        "runs": [
            {
                "indexer": run["indexer"],
                "version": run["version"],
                "status": run["status"],
                "receipt_sha256": run.get("receipt_sha256"),
                # What the facts read from the index carry as ``receipt``.
                "stamp_sha256": run.get("stamp_sha256"),
            }
            for run in report["runs"]
        ],
        "uncovered": sorted(
            path
            for path, entry in report["coverage"].items()
            if entry["status"] != "covered"
        ),
    }
    from deepthought.analysis.tools.scip.indexers import _dependencies_complete

    while len(_INDEXED_COMPLETE) >= 8:
        _INDEXED_COMPLETE.pop(next(iter(_INDEXED_COMPLETE)))
    _INDEXED_COMPLETE[id(receipts)] = (
        receipts,
        all(
            _dependencies_complete(
                run.get("dependencies"), run.get("dependencies_settled", False)
            )
            for run in report["runs"]
        ),
    )
    return receipts, indexes


# Tools that resolve names through the SCIP indexes (graph_cli passes them
# the same indexes).
SCIP_TOOLS = frozenset({"tree-sitter", "data-contracts", "service-contracts"})


# Tools that take the Go call graph (go_callgraph.analyzed_calls).
CALL_GRAPH_TOOLS = frozenset({"tree-sitter", "service-contracts"})


def _check_go_early(scenario, workspace):
    """Start what the Go tools need from the scenario's Go modules, beside
    the indexers instead of after them: the call graph (for a tool in
    CALL_GRAPH_TOOLS), in a process of its own, and the type checker's
    facts (go_facts), in a thread whose runs this process keeps for every
    tool that asks for them. Both start once the modules' requirements are
    in the module cache (downloaded in that thread first). Returns the
    thread, to join before a tool runs; a failure is left for the tool that
    asks to meet."""
    from deepthought.analysis.adapters.languages.go import (
        callgraph as go_callgraph,
        facts as go_facts,
    )

    files = tuple(scenario["source"]["files"])
    go_files = [name for name in files if name.endswith(".go")]
    declared = sorted(
        {
            posixpath.dirname(name)
            for name in files
            if posixpath.basename(name) == "go.mod"
        },
        key=len,
        reverse=True,
    )
    # The modules holding Go files, each file in its innermost module.
    modules = sorted(
        {
            next(
                (m for m in declared if not m or name.startswith(m + "/")),
                None,
            )
            for name in go_files
        }
        - {None}
    )
    if not modules:
        return None

    def check():
        # The modules' requirements first: on a box whose module cache does
        # not hold them yet, the call graph and the type checker would load
        # none of the packages that import them, and keep those failures.
        # The indexers' own download then finds them in the cache.
        from deepthought.analysis.adapters.languages.go.dependencies import download
        from deepthought.analysis.tools.scip.indexers import go_modules

        with tempfile.TemporaryDirectory(prefix="deepthought-go-early-") as scratch:
            try:
                download(workspace, go_modules(workspace) or ["."], Path(scratch))
            except Exception:
                logger.debug("downloading Go modules early failed", exc_info=True)
        if scenario["tool"] in CALL_GRAPH_TOOLS:
            go_callgraph.start_early(workspace, files)
        try:
            go_facts.collect(workspace, go_files, modules)
        except Exception:
            logger.debug("checking Go modules early failed", exc_info=True)

    thread = threading.Thread(target=check, name="go-facts-early", daemon=True)
    thread.start()
    return thread


def _read_early(scenario, tool, repository):
    """Read and parse the workspace in a thread beside the SCIP indexers, for
    a tool that reads it as its first step (``read_sources``): the tool's own
    read then reuses every unchanged file. Returns the thread, to join before
    the tool runs; a failure is left for the tool's own read to meet."""
    read_sources = getattr(tool, "read_sources", None)
    if read_sources is None:
        return None

    def read():
        try:
            read_sources(
                repository,
                languages=set(scenario["languages"]),
                file_patterns=_patterns(scenario["source"]["files"]),
            )
        except Exception:
            logger.debug("reading the workspace early failed", exc_info=True)

    thread = threading.Thread(target=read, name="read-early", daemon=True)
    thread.start()
    return thread


def _shared_dict(output):
    """``output.to_dict()`` without copying the records: the dict holds the
    output's own labels, properties and matches. Nothing here changes them,
    and copying a large graph took longer than every check made on it."""
    # Fresh acyclic dicts only: a collection pass would walk the whole output.
    paused = gc.isenabled()
    gc.disable()
    try:
        return {
            "nodes": [vars(node).copy() for node in output.nodes],
            "relationships": [vars(rel).copy() for rel in output.relationships],
            "metadata": output.metadata.to_dict(),
        }
    finally:
        if paused:
            gc.enable()


def prepare(
    scenario,
    workspace,
    *,
    registry=None,
    tool_access=None,
    scip=None,
    outputs=None,
    digest_output=True,
    on_analysed=None,
    verified=None,
):
    """Run a registered tool and prepare separate actor contexts plus private oracle.

    The returned preparation contains private grading material. Give actors ONLY
    one member of contexts. This separation is not an OS security boundary.
    An optional trusted tool_access descriptor replaces raw graph injection with
    command/help information. The caller provisions and isolates that service;
    this harness neither executes the descriptor nor verifies service contents.
    ``scip``, a dict, keeps the ingested SCIP indexes for later calls on the
    same scenario: tools contributing to one graph are indexed once.
    ``outputs``, a list, receives the tool's StandardizedOutput (it shares its
    records with ``private_tool_output``). ``digest_output=False`` leaves
    ``tool_output_sha256`` None for a caller that combines several outputs
    and digests the combination instead. ``on_analysed`` is called once the
    tool's source analysis is in memory for later tools to reuse
    (engine.AFTER_ANALYSIS), or before returning if the tool made none.
    ``verified``, a source check (``_verify_source``) the caller made on this
    scenario's workspace, stands in for this call's checks: the caller checks
    the source again after its last call.
    """
    scenario = (
        load_scenario(scenario)
        if isinstance(scenario, (str, Path))
        else validate_scenario(scenario)
    )
    access = None if tool_access is None else _tool_access(tool_access)
    if verified is None:
        before = _verify_source(scenario, workspace)
    elif verified.get("files_sha256") == _digest(
        scenario["source"]["files"]
    ) and verified.get("workspace") == str(Path(workspace).resolve(strict=True)):
        before = verified
    else:
        raise ValueError("Verified source is not this scenario's workspace")
    if registry is None:
        from deepthought.analysis.engine.tools import load_tools

        registry = load_tools()
    tool = registry.get_tool(scenario["tool"], Path(before["workspace"]))
    if tool is None:
        raise ValueError("Unknown analysis tool: " + scenario["tool"])
    if any(not tool.supports_language(x) for x in scenario["languages"]):
        raise ValueError("Scenario requests an unsupported tool language")
    started = time.monotonic()
    repository = scenario["source"].get("repository", "synthetic://" + scenario["id"])
    kept_key = _kept_key(scenario, before, tool)
    kept = _kept_output(kept_key)
    if kept is not None:
        indexed, output = kept
        data = _shared_dict(output)
    else:
        indexed, output, recorded = _run_prepared_tool(
            scenario, before, tool, repository, scip, on_analysed
        )
        on_analysed = None
        data = _shared_dict(output)
        _keep_output(kept_key, indexed, output, data, recorded)
    if on_analysed is not None:
        on_analysed()
    if outputs is not None:
        outputs.append(output)
    del output
    # Refuses what is not canonical JSON, as _json would, without its text.
    data_sha256 = _digest(data) if digest_output else None
    if verified is None and _verify_source(scenario, workspace) != before:
        raise ValueError("Source changed during tool preparation")
    return _prepared(
        scenario, before, tool, access, indexed, data, data_sha256, started
    )


def _run_prepared_tool(scenario, before, tool, repository, scip, on_analysed=None):
    """(SCIP receipts, tool output, what code produced them) for one tool's
    run on the verified workspace."""
    from ..analysis.engine.code_trace import Trace, trace

    recorded = Trace()
    recorded.complete = True
    scratch = tempfile.mkdtemp(prefix="deepthought-scip-")
    try:
        # The tree-sitter tool binds calls from the pinned SCIP indexers, as
        # every graph import does (graph_cli.index_scip).
        if scenario["tool"] not in SCIP_TOOLS:
            indexed, scip_indexes = None, []
        elif scip is not None and "indexes" in scip:
            indexed, scip_indexes = scip["indexes"]
            # The code that made the shared indexes made this output too.
            _merge_trace(recorded, scip.get("trace"))
        elif (kept := _kept_indexes(scenario, before)) is not None:
            # The same indexes an earlier run made from this source with the
            # same code: none of their indexers, installs or probes run again.
            indexed, scip_indexes, indexing = kept
            _merge_trace(recorded, indexing)
            if scip is not None:
                scip["indexes"] = (indexed, scip_indexes)
                scip["trace"] = indexing
        else:
            checking = None
            if "go" in scenario["languages"]:
                checking = _check_go_early(scenario, before["workspace"])
            try:
                with trace() as indexing:
                    reading = _read_early(scenario, tool, repository)
                    try:
                        indexed, scip_indexes = _index_scip(
                            scenario, before["workspace"], scratch, repository
                        )
                    finally:
                        if reading is not None:
                            reading.join()
            finally:
                if checking is not None:
                    checking.join()
            _merge_trace(recorded, indexing)
            _keep_indexes(scenario, before, indexed, scip_indexes, indexing)
            if scip is not None:
                scip["indexes"] = (indexed, scip_indexes)
                scip["trace"] = indexing

        async def run_tool():
            try:
                if not await tool.check_availability():
                    raise ValueError("Requested analysis tool is unavailable")
                return await tool.analyze(
                    repository,
                    languages=set(scenario["languages"]),
                    file_patterns=_patterns(scenario["source"]["files"]),
                    **({"scip_indexes": scip_indexes} if indexed is not None else {}),
                )
            finally:
                await tool.cleanup()

        from ..analysis.engine import orchestrator as engine

        called = []

        def analysed():
            called.append(True)
            on_analysed()

        if on_analysed is not None:
            engine.AFTER_ANALYSIS.append(analysed)
        try:
            with trace() as running:
                output = asyncio.run(run_tool())
        finally:
            if on_analysed is not None and analysed in engine.AFTER_ANALYSIS:
                engine.AFTER_ANALYSIS.remove(analysed)
        if on_analysed is not None and not called:
            on_analysed()
        _merge_trace(recorded, running)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return indexed, output, recorded


def _merge_trace(into, recorded):
    if recorded is None or not recorded.complete:
        into.complete = False
        return
    into.functions |= recorded.functions
    into.programs |= recorded.programs


# A tool's kept output is reused when nothing that decides it changed
# (``_kept_key``, ``deepthought.analysis.engine.code_trace``); set to 0 to
# always run tools.
REUSE_VARIABLE = "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS"
# The most bytes kept outputs take; the least recently used go first.
KEPT_BYTES_VARIABLE = "DEEPTHOUGHT_KEPT_OUTPUT_BYTES"
KEPT_BYTES = 4 * 1024**3
# Bumped when what a kept output means changes.
KEPT_OUTPUT_VERSION = 2
# The environment variables a tool's output can depend on: the engine's own
# settings and those of the toolchains it runs (Go, Python and pip, Node and
# its package managers, the JVM, Rust) and the locale. The rest of the
# environment (credentials, proxies, terminal and session variables, which
# change from one shell to the next) only decides whether a download
# succeeds, and an output made from a failed one is not kept. Which program
# a name on PATH ran is recorded with the code (``code_trace``), so PATH
# itself is left out.
_DECIDING = (
    "DEEPTHOUGHT_",
    "GO",
    "CGO_",
    "PIP_",
    "PYTHON",
    "UV_",
    "VIRTUAL_ENV",
    "NODE_",
    "NPM_CONFIG_",
    "YARN_",
    "PNPM_",
    "COREPACK_",
    "BUN_",
    "JAVA_",
    "MAVEN_",
    "GRADLE_",
    "CARGO_",
    "RUSTUP_",
    "LANG",
    "LC_",
    "TZ",
)
# Engine settings that do not change what a tool produces (the directory
# of running heavy programs is new in every process that indexes).
_UNDECIDING = (
    "DEEPTHOUGHT_CODE_TRACE",
    "DEEPTHOUGHT_NEO4J_",
    "DEEPTHOUGHT_HEAVY_PROGRAMS",
)


def _kept_key(scenario, before, tool):
    """The name of a tool's kept output for this scenario and workspace
    state, or None when outputs are not reused here: the scenario, the
    pinned revision and the files outside it the workspace holds (changed or
    untracked, ignored files aside), the tool and the environment. Which
    code ran is checked when the output is read (``code_trace``)."""
    import os

    if os.environ.get(REUSE_VARIABLE, "1") == "0" or before.get("revision") is None:
        return None
    try:
        status = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                before["workspace"],
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
            ],
            capture_output=True,
            timeout=300,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    local = []
    for entry in status.split(b"\0"):
        if len(entry) > 3:
            path = Path(before["workspace"]) / os.fsdecode(entry[3:])
            try:
                content = sha256(path.read_bytes()).hexdigest()
            except OSError:
                content = None
            local.append([os.fsdecode(entry), content])
    environment = sorted(
        [name, _without_engine(name, value)]
        for name, value in os.environ.items()
        if name.upper().startswith(_DECIDING) and not name.startswith(_UNDECIDING)
    )
    return _digest(
        {
            "version": KEPT_OUTPUT_VERSION,
            "scenario": _digest(scenario),
            "source": before,
            "local": local,
            "tool": [tool.metadata.name, tool.metadata.version],
            "environment": _digest(environment),
        }
    )


def _indexes_key(scenario, before):
    """The name of the SCIP indexes kept for this scenario's source, as
    ``_kept_key`` names a tool's output: every tool of the scenario shares
    them."""
    from types import SimpleNamespace

    indexes = SimpleNamespace(
        metadata=SimpleNamespace(name="scip-indexes", version=KEPT_OUTPUT_VERSION)
    )
    return _kept_key({**scenario, "tool": None}, before, indexes)


def _kept_indexes(scenario, before):
    """(SCIP receipts, ingested indexes, the trace of the code that made
    them) an earlier run kept for this source when that code is unchanged,
    or None."""
    from ..analysis.engine.code_trace import Trace

    key = _indexes_key(scenario, before)
    kept = _kept_output(key)
    if kept is None:
        return None
    try:
        code = json.loads((_kept_path(key) / "code.json").read_text())
    except (OSError, ValueError):
        return None
    indexed, indexes = kept
    made = Trace()
    made.complete = True
    made.functions = {tuple(name.split("\0", 1)) for name in code["functions"]}
    made.programs = set(code["programs"])
    # Kept only when every install was complete (``_keep_indexes``).
    _INDEXED_COMPLETE[id(indexed)] = (indexed, True)
    return indexed, indexes, made


def _keep_indexes(scenario, before, indexed, indexes, indexing):
    """Keep the SCIP indexes this run made for later runs on the same
    source, when the code that made them was fully traced and every install
    was complete. They are written here, at once: the tool that reads them
    is still to run, and holds them in memory meanwhile."""
    if indexed is None or not indexing.complete:
        return
    if not _scip_dependencies_complete(indexed):
        return
    key = _indexes_key(scenario, before)
    if key is not None:
        _write_kept(_kept_path(key), indexed, indexes, indexing)


def _without_engine(name, value):
    """``value`` of a search path variable with the folder this engine is
    loaded from named by a placeholder: which engine code ran is recorded
    with the code (``code_trace``), whatever folder it was checked out in."""
    import os

    if name.upper() != "PYTHONPATH":
        return value
    engine = Path(__file__).resolve().parents[2]
    return os.pathsep.join(
        "<engine>" if entry and Path(entry).resolve() == engine else entry
        for entry in value.split(os.pathsep)
    )


def _kept_path(key):
    from ..common.cache import cache_directory

    return cache_directory() / "tool-outputs" / key[:2] / key


def _kept_output(key):
    """(SCIP receipts, tool output) kept under ``key`` by a run of the same
    code, or None."""
    import os
    import pickle

    from ..analysis.engine.code_trace import unchanged

    if key is None:
        return None
    _wait_for_writers()
    directory = _kept_path(key)
    try:
        if not unchanged(json.loads((directory / "code.json").read_text())):
            return None
        with open(directory / "output.pickle", "rb") as stream:
            kept = pickle.load(stream)
        # Most recently used: kept longest (``_prune_kept``).
        os.utime(directory / "output.pickle")
        return kept
    except (OSError, ValueError, EOFError, pickle.UnpicklingError):
        return None


def _keep_output(key, indexed, output, data, recorded):
    """Keep a successful output whose code was fully traced, made from
    indexes whose dependencies were all installed."""
    import os

    if key is None or not recorded.complete:
        return
    metrics = data.get("metadata", {}).get("custom_metrics", {})
    if metrics.get("analysis_status") != "succeeded" or data["metadata"].get("errors"):
        return
    if not _scip_dependencies_complete(indexed):
        return
    directory = _kept_path(key)
    # Writing pays off only on a later run: a child process writes it while
    # this one goes on, when memory holds a copy of this process.
    from ..common.tool_processes import affordable_children

    _wait_for_writers()
    if affordable_children(1):
        pid = os.fork()
        if pid:
            _WRITERS.append(pid)
            return
        try:
            # The collector would visit every object, copying its page.
            gc.disable()
            _write_kept(directory, indexed, output, recorded)
        finally:
            os._exit(0)
    _write_kept(directory, indexed, output, recorded)


# Processes writing kept outputs (_keep_output); waited for before a kept
# output is read, and before this process exits.
_WRITERS = []
atexit.register(lambda: _wait_for_writers())


def _wait_for_writers():
    import os

    while _WRITERS:
        try:
            os.waitpid(_WRITERS.pop(), 0)
        except ChildProcessError:
            pass


def _write_kept(directory, indexed, output, recorded):
    import os
    import pickle

    from ..analysis.engine.code_trace import fingerprint

    try:
        directory.mkdir(parents=True, exist_ok=True)
        staged = directory / f".output.{os.getpid()}"
        with open(staged, "wb") as stream:
            pickle.dump((indexed, output), stream, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(staged, directory / "output.pickle")
        staged = directory / f".code.{os.getpid()}"
        staged.write_text(json.dumps(fingerprint(recorded)))
        os.replace(staged, directory / "code.json")
    except OSError:
        return
    _prune_kept(directory.parent.parent)


def _prune_kept(root):
    """Delete the least recently used kept outputs past the byte budget."""
    import os

    try:
        budget = int(os.environ.get(KEPT_BYTES_VARIABLE, KEPT_BYTES))
    except ValueError:
        budget = KEPT_BYTES
    entries = []
    for directory in root.glob("*/*"):
        try:
            used = (directory / "output.pickle").stat().st_mtime
            size = sum(f.stat().st_size for f in directory.iterdir())
        except OSError:
            continue
        entries.append((used, size, directory))
    total = sum(size for _, size, _ in entries)
    for _, size, directory in sorted(entries, key=lambda entry: entry[0]):
        if total <= budget:
            break
        shutil.rmtree(directory, ignore_errors=True)
        total -= size


def _scip_dependencies_complete(indexed):
    """Whether every SCIP run behind these receipts installed all it needed
    (``indexers._dependencies_complete``): an output made while an install
    failed is made again next time."""
    if indexed is None:
        return True
    found = _INDEXED_COMPLETE.get(id(indexed))
    return found is not None and found[0] is indexed and found[1]


# {id(receipts): (receipts, whether their runs' installs were complete)} for
# the last indexes ``_index_scip`` made.
_INDEXED_COMPLETE = {}


def _prepared(scenario, before, tool, access, indexed, data, data_sha256, started):
    metrics = data.get("metadata", {}).get("custom_metrics", {})
    status = metrics.get("analysis_status", "unknown")
    model_tokens = metrics.get("model_tokens")
    if model_tokens is not None and (type(model_tokens) is not int or model_tokens < 0):
        raise ValueError("Tool model_tokens must be a nonnegative integer or unknown")
    common = {
        "schema_version": 1,
        "scenario_id": scenario["id"],
        "task": scenario["task"],
        "workspace": before["workspace"],
        "files": sorted(scenario["source"]["files"]),
        "instructions": "Read source in place without changing files or running builds. "
        + _grader(scenario).instructions,
    }
    contexts = {
        "baseline": {**common, "condition": "baseline"},
        "treatment": {**common, "condition": "treatment", "tool_output": data},
    }
    if access is not None:
        contexts["treatment"].pop("tool_output")
        contexts["treatment"]["tool_access"] = access
    provenance = {
        "source": before,
        "scenario_sha256": _digest(scenario),
        "tool": {"name": tool.metadata.name, "version": tool.metadata.version},
        "tool_output_sha256": data_sha256,
        "tool_status": status,
        "actor_context_sha256": {
            arm: _digest(context) for arm, context in contexts.items()
        },
    }
    if indexed is not None:
        provenance["scip"] = indexed
    if access is not None:
        provenance["delivery_mode"] = "tool_access"
        provenance["tool_access_sha256"] = _digest(access)
    result = {
        "schema_version": 1,
        "scenario": scenario,
        "provenance": provenance,
        "input_id": _digest(provenance),
        "contexts": contexts,
        "preparation": {
            "wall_seconds": time.monotonic() - started,
            "model_tokens": model_tokens,
        },
    }
    if access is not None:
        result["private_tool_output"] = data
    return result


def _grade_declarations(scenario, answer):
    """Compare declaration claims to independently reviewed labels."""
    expected = {_fact(row) for row in scenario["expected"]}
    invalid = []
    duplicates = []
    observed = set()
    relationships = []
    if not isinstance(answer, dict) or set(answer) - {
        "claims",
        "relationships",
        "limitations",
    }:
        invalid.append("Answer must contain only claims, relationships and limitations")
    if not isinstance(answer, dict) or not isinstance(answer.get("claims"), list):
        invalid.append("Answer claims must be a list")
    else:
        for row in answer["claims"]:
            try:
                fact = _fact(row)
                if fact in observed:
                    duplicates.append(row)
                observed.add(fact)
            except ValueError as exc:
                invalid.append(str(exc))
        rels = answer.get("relationships", [])
        if not isinstance(rels, list):
            invalid.append("Relationships must be a list")
        else:
            relationships = rels
        limits = answer.get("limitations", [])
        if not isinstance(limits, list) or any(not isinstance(x, str) for x in limits):
            invalid.append("Limitations must be strings")

    def rows(facts):
        return [dict(zip(FACT_KEYS, fact)) for fact in sorted(facts)]

    missing, extra = expected - observed, observed - expected
    return {
        "quality_pass": not (
            missing or extra or invalid or duplicates or relationships
        ),
        "missing": rows(missing),
        "extra": rows(extra),
        "invalid": invalid,
        "duplicates": duplicates,
        "unsupported_relationships": relationships,
        "expected_count": len(expected),
        "correct_count": len(expected & observed),
        "precision": len(expected & observed) / len(observed) if observed else 0.0,
        "recall": len(expected & observed) / len(expected),
    }


register_grader(
    "declarations-v1",
    Grader(
        validate_expected=_validate_declarations,
        score=_grade_declarations,
        instructions=(
            "Return JSON with claims [{file,symbol,kind,line}], relationships [] "
            "and optional limitations. Use these exact case-sensitive kind labels: "
            "Class, Function, Method, Interface, Enum, TypeAlias, Namespace. "
            "For Python, a named function directly in a class's lexical scope is "
            "Method; a function nested inside another function or method is "
            "Function. Async declarations use the same Function or Method labels, "
            "not separate async kinds. For TypeScript, method declarations and "
            "signatures are Method; named functions and identifier-bound arrow "
            "functions are Function. Join enclosing named declarations and the "
            "declaration name with dots for symbol. Use the 1-based start line of "
            "the declaration syntax, excluding decorators; for an identifier-bound "
            "arrow function use its variable declarator's start line. Report "
            "declarations only; no inferred calls or execution claims."
        ),
    ),
)


def grade(scenario, answer):
    """Use the independently registered grader, never caller-provided pass flags."""
    scenario = validate_scenario(scenario)
    result = _grader(scenario).score(scenario, deepcopy(answer))
    if not isinstance(result, dict) or type(result.get("quality_pass")) is not bool:
        raise ValueError("Grader must return an explicit boolean quality_pass")
    _json(result)
    return result


def _usage(usage):
    if usage is not None and not isinstance(usage, dict):
        raise ValueError("Usage must be an object or unknown")
    usage = usage or {}
    if set(usage) - set(USAGE_KEYS):
        raise ValueError("Unknown usage fields")
    result = {}
    for key in USAGE_KEYS:
        value = usage.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("Token counts must be nonnegative integers or unknown")
        result[key] = value
    for subset, total in [
        ("cached_input_tokens", "input_tokens"),
        ("reasoning_output_tokens", "output_tokens"),
    ]:
        if (
            result[subset] is not None
            and result[total] is not None
            and result[subset] > result[total]
        ):
            raise ValueError("Token subset exceeds total")
    return result


def finalize_record(
    prepared,
    arm,
    answer,
    *,
    usage=None,
    agent=None,
    execution=None,
    kind="scripted_control",
    run_id=None,
    graph_queries=None,
):
    """Grade first, then attach explicitly caller-reported telemetry; no billing inference."""
    if arm not in {"baseline", "treatment"} or kind not in {
        "agent",
        "scripted_control",
    }:
        raise ValueError("Unknown arm or execution kind")
    scenario = validate_scenario(prepared["scenario"])
    if (
        _digest(scenario) != prepared["provenance"]["scenario_sha256"]
        or _digest(prepared["provenance"]) != prepared["input_id"]
    ):
        raise ValueError("Preparation identity mismatch")
    contexts = prepared.get("contexts")
    if not isinstance(contexts, dict) or set(contexts) != {"baseline", "treatment"}:
        raise ValueError("Preparation needs both original actor contexts")
    for name, context in contexts.items():
        if _digest(context) != prepared["provenance"]["actor_context_sha256"].get(name):
            raise ValueError("Actor context changed after preparation")
    if prepared["provenance"].get("delivery_mode") == "tool_access":
        treatment = contexts["treatment"]
        access = _tool_access(treatment.get("tool_access"))
        if "tool_output" in treatment or _digest(access) != prepared["provenance"].get(
            "tool_access_sha256"
        ):
            raise ValueError("Tool access differs from prepared identity")
        data = prepared.get("private_tool_output")
    else:
        data = contexts["treatment"].get("tool_output")
    if _digest(data) != prepared["provenance"]["tool_output_sha256"]:
        raise ValueError("Tool output differs from prepared identity")
    if prepared["provenance"].get("evaluation_interface") == "neo4j":
        graph = prepared.get("neo4j")
        if _digest(graph) != prepared["provenance"].get("neo4j_sha256"):
            raise ValueError("Neo4j readback identity mismatch")
    quality = grade(scenario, answer)
    source_ok, source_error = True, None
    try:
        _verify_source(scenario, prepared["provenance"]["source"]["workspace"])
    except (OSError, ValueError) as exc:
        source_ok, source_error = False, str(exc)
    agent = deepcopy(
        agent if agent is not None else {"model": "unknown", "settings": {}}
    )
    if (
        not isinstance(agent, dict)
        or set(agent) != {"model", "settings"}
        or not isinstance(agent["model"], str)
        or not agent["model"]
        or not isinstance(agent["settings"], dict)
    ):
        raise ValueError("Agent requires model and settings")
    if execution is None:
        execution = {
            "status": "unknown" if kind == "agent" else "completed",
            "wall_seconds": None,
        }
    if (
        not isinstance(execution, dict)
        or set(execution) != {"status", "wall_seconds"}
        or execution["status"]
        not in {
            "completed",
            "failed",
            "timed_out",
            "cancelled",
            "unknown",
        }
    ):
        raise ValueError("Invalid execution receipt")
    wall = execution["wall_seconds"]
    if wall is not None and (
        type(wall) not in {int, float} or not math.isfinite(wall) or wall < 0
    ):
        raise ValueError("Wall time must be finite, nonnegative or unknown")
    record = {
        "schema_version": 1,
        "arm": arm,
        "kind": kind,
        "input_id": prepared["input_id"],
        "provenance": deepcopy(prepared["provenance"]),
        "scenario": scenario,
        "actor_context_sha256": prepared["provenance"]["actor_context_sha256"][arm],
        "answer": deepcopy(answer),
        "quality": quality,
        "quality_sha256": _digest(quality),
        "agent": agent,
        "execution": deepcopy(execution),
        "usage": _usage(usage),
        "usage_provenance": "caller_reported_not_authenticated",
        "source_unchanged": source_ok,
        "source_error": source_error,
        "preparation": deepcopy(prepared["preparation"]),
    }
    if prepared["provenance"].get("evaluation_interface") == "neo4j":
        record["neo4j"] = deepcopy(prepared["neo4j"])
    record["run_id"] = run_id
    record["graph_queries"] = deepcopy(graph_queries)
    from .neo4j import assess_graph_evidence

    assess_graph_evidence(record)
    record["record_id"] = _digest(record)
    return record


record = finalize_record


def _check_record(value):
    record = deepcopy(value)
    claimed = record.pop("record_id", None)
    if _digest(record) != claimed:
        raise ValueError("Record identity mismatch")
    if record["schema_version"] != 1:
        raise ValueError("Unsupported record version")
    scenario = validate_scenario(record["scenario"])
    if (
        _digest(scenario) != record["provenance"]["scenario_sha256"]
        or _digest(record["provenance"]) != record["input_id"]
    ):
        raise ValueError("Record provenance mismatch")
    if record["actor_context_sha256"] != record["provenance"][
        "actor_context_sha256"
    ].get(record["arm"]):
        raise ValueError("Record actor context identity mismatch")
    quality = grade(scenario, record["answer"])
    if quality != record["quality"] or _digest(quality) != record["quality_sha256"]:
        raise ValueError("Caller cannot override quality grading")
    _usage(record["usage"])
    from .neo4j import assess_graph_evidence

    assess_graph_evidence(record)
    return record


def compare(baseline_record, treatment_record):
    """Describe matched outcomes, retaining failures, unknowns and control-only runs."""
    b, t = _check_record(baseline_record), _check_record(treatment_record)
    if b["arm"] != "baseline" or t["arm"] != "treatment":
        raise ValueError("Pair requires baseline then treatment")
    if b["input_id"] != t["input_id"] or _digest(b["agent"]) != _digest(t["agent"]):
        raise ValueError("Pair has different inputs, model or settings")
    result = {
        "schema_version": 1,
        "status": "not_comparable",
        "token_reduction": None,
        "absolute_tokens_saved": None,
        "benefit_demonstrated": False,
        "usage_provenance": "caller_reported_not_authenticated",
        "arms": {},
        "limits": [
            "One descriptive pair is not statistical or enterprise validation.",
            "Actor context separation is not a sandbox or oracle confidentiality guarantee.",
            "Record hashes identify content, not authenticity; independent receipts/review remain required.",
            "Preparation time is separate and must be counted for cold-use conclusions.",
        ],
    }
    from .neo4j import assess_graph_evidence

    graph_evidence = assess_graph_evidence(t)
    result["graph_interface"] = graph_evidence
    result["analysis_tool_evaluation_accepted"] = False
    totals = []
    for name, item in [("baseline", b), ("treatment", t)]:
        u = item["usage"]
        total = (
            u["input_tokens"] + u["output_tokens"]
            if all(u[k] is not None for k in ("input_tokens", "output_tokens"))
            else None
        )
        complete = item["execution"]["status"] == "completed" and total is not None
        totals.append(total if complete else None)
        result["arms"][name] = {
            "quality": item["quality"],
            "execution": item["execution"],
            "usage": u,
            "total_tokens": total if complete else None,
            "reported_tokens": total,
            "primary_usage_complete": complete,
            "source_unchanged": item["source_unchanged"],
            "kind": item["kind"],
            "record_id": (baseline_record if name == "baseline" else treatment_record)[
                "record_id"
            ],
        }
    result["observed_pair_tokens"] = (
        sum(totals) if all(v is not None for v in totals) else None
    )
    result["known_reported_tokens"] = sum(
        row["reported_tokens"]
        for row in result["arms"].values()
        if row["reported_tokens"] is not None
    )
    result["known_reported_tokens_scope"] = (
        "Known caller-reported counts only; incomplete/unknown activity may add cost."
    )
    result["unknown_or_incomplete_usage"] = any(v is None for v in totals)
    result["preparation"] = t["preparation"]
    result["token_reduction_scope"] = "actor_input_plus_output_only"
    upstream = t["preparation"].get("model_tokens")
    if upstream is not None and (type(upstream) is not int or upstream < 0):
        raise ValueError("Invalid upstream model-token accounting")
    result["pipeline_tokens"] = {
        "baseline": totals[0],
        "treatment": totals[1] + upstream
        if totals[1] is not None and upstream is not None
        else None,
        "scope": "One cold preparation charged to treatment; actor usage remains caller-reported.",
    }
    if any(item["kind"] != "agent" for item in (b, t)):
        result["status"] = "scripted_control_only"
    elif any(item["execution"]["status"] != "completed" for item in (b, t)):
        result["status"] = "incomplete_execution"
    elif not all(
        item["quality"]["quality_pass"] and item["source_unchanged"] for item in (b, t)
    ):
        result["status"] = "quality_or_source_failure"
    elif t["provenance"]["tool_status"] != "succeeded":
        result["status"] = "incomplete_tool_output"
    elif b["agent"]["model"] == "unknown":
        result["status"] = "unknown_agent"
    elif any(v is None for v in totals):
        result["status"] = "unknown_usage"
    elif totals[0] == 0:
        result["status"] = "zero_baseline_usage"
    else:
        result["token_reduction"] = 1 - totals[1] / totals[0]
        result["absolute_tokens_saved"] = totals[0] - totals[1]
        result["status"] = (
            "observed_caller_reported_reduction"
            if totals[1] < totals[0]
            else "observed_caller_reported_no_reduction"
        )
    if result["status"].startswith("observed_caller_reported"):
        if graph_evidence["status"] == "verified_neo4j_access":
            baseline_run = b.get("run_id")
            if not isinstance(baseline_run, str) or not baseline_run.strip():
                result["status"] = "unverified_baseline_run"
                result["token_reduction"] = None
                result["absolute_tokens_saved"] = None
            elif baseline_run == t.get("run_id") or b.get("graph_queries"):
                result["status"] = "invalid_baseline_graph_access"
                result["token_reduction"] = None
                result["absolute_tokens_saved"] = None
            else:
                result["analysis_tool_evaluation_accepted"] = True
        else:
            result["status"] = graph_evidence["status"]
            if graph_evidence["status"] != "raw_context_control":
                result["token_reduction"] = None
                result["absolute_tokens_saved"] = None
    return result
