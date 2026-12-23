"""CLI adapter for the original engine's graph write and context/query services.

No extraction or query logic is implemented here; both remain in their owning
AnalysisTool, WriteCoordinator and GraphQueryService. Credentials come from the
environment or the settings file and are never accepted as command-line
arguments or emitted.
"""

import argparse
import asyncio
import gc
import json
import logging
import os
from pathlib import Path
import sys

logger = logging.getLogger(__name__)


# What ``index`` runs when no --tool is given: declarations, calls and types
# (tree-sitter, bound to the SCIP indexes every run writes), then the
# components that manifests and deploy files declare (Compose, Helm,
# kustomize, with their environment settings and links), the contracts
# between services, and the tables and columns code reads and writes.
DEFAULT_TOOLS = ("tree-sitter", "components", "service-contracts", "data-contracts")


def settings_file():
    """Where a desktop app's servers find the database when the app was not
    started from a shell that sets it: ``NAME=value`` lines."""
    folder = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(folder) / "deepthought" / "env"


def _setting(name, kept, default=None):
    return os.environ.get(name) or kept.get(name) or default


def _kept_settings():
    try:
        lines = settings_file().read_text().splitlines()
    except OSError:
        return {}
    pairs = (line.strip().removeprefix("export ").partition("=") for line in lines)
    return {
        name.strip(): value.strip().strip("'\"")
        for name, sep, value in pairs
        if sep and not name.startswith("#")
    }


def connection_settings():
    kept = _kept_settings()
    uri = _setting("DEEPTHOUGHT_NEO4J_URI", kept)
    password = _setting("DEEPTHOUGHT_NEO4J_PASSWORD", kept)
    if not uri or not password:
        raise ValueError(
            "Set DEEPTHOUGHT_NEO4J_URI and DEEPTHOUGHT_NEO4J_PASSWORD, in the "
            f"environment or in {settings_file()}"
        )
    database = _setting("DEEPTHOUGHT_NEO4J_DATABASE", kept, "neo4j")
    if database == "system":
        raise ValueError("The system database is not a code graph")
    return dict(
        uri=uri,
        user=_setting("DEEPTHOUGHT_NEO4J_USER", kept, "neo4j"),
        password=password,
        database=database,
    )


def workspace_setting():
    """The working copy graph answers are checked against
    (``DEEPTHOUGHT_WORKSPACE``; see GraphQueryService freshness), or None."""
    return os.environ.get("DEEPTHOUGHT_WORKSPACE") or None


def query_observer():
    """Load optional evaluation instrumentation only when explicitly configured."""
    keys = (
        "DEEPTHOUGHT_EVAL_INPUT_ID",
        "DEEPTHOUGHT_EVAL_RUN_ID",
        "DEEPTHOUGHT_EVAL_QUERY_LOG",
    )
    if not any(os.environ.get(key) for key in keys):
        return None
    from ..evaluation.neo4j import query_recorder_from_environment

    return query_recorder_from_environment()


def parser():
    p = argparse.ArgumentParser(
        description="DeepThought Neo4j graph import and queries"
    )
    commands = p.add_subparsers(dest="command", required=True)
    index = commands.add_parser(
        "index", help="Run an AnalysisTool and persist its graph"
    )
    index.add_argument("workspace", type=Path)
    index.add_argument(
        "--tool",
        action="append",
        help="Repeat to run registered tools in order; default: "
        + ", ".join(DEFAULT_TOOLS),
    )
    index.add_argument(
        "--snapshot", help="Explicit graph revision, required for multiple tools"
    )
    index.add_argument("--repository-id", required=True)
    index.add_argument(
        "--language",
        action="append",
        choices=(
            "c",
            "cpp",
            "csharp",
            "go",
            "java",
            "javascript",
            "php",
            "python",
            "ruby",
            "rust",
            "typescript",
        ),
    )
    index.add_argument("--include", action="append")
    index.add_argument("--exclude", action="append")
    index.add_argument(
        "--max-files",
        type=int,
        help="Source file limit for --tool data-contracts, default 250000",
    )
    index.add_argument(
        "--scip-index",
        type=Path,
        action="append",
        help="Read this source-bound SCIP index in --tool scip instead of the "
        "indexes the run writes; repeat for one index per indexer",
    )
    index.add_argument(
        "--indexer-timeout",
        type=int,
        help="Seconds each SCIP indexer may run (default: "
        "$DEEPTHOUGHT_INDEXER_TIMEOUT, else 600 plus 0.5 per source file)",
    )
    index.add_argument(
        "--scip-output-dir",
        type=Path,
        help="Keep the SCIP indexes this run writes here "
        "(default: a temporary directory)",
    )
    index.add_argument(
        "--previous-artifact",
        type=Path,
        help="Earlier tree-sitter analysis; unchanged files need no parsing",
    )
    index.add_argument(
        "--max-artifact-bytes",
        type=int,
        default=50_000_000,
        help="Largest --previous-artifact read (default 50000000)",
    )
    index.add_argument(
        "--write-artifact",
        type=Path,
        help="Write this tree-sitter analysis here, for the next --previous-artifact",
    )
    index.add_argument(
        "--changed-only",
        action="store_true",
        help="Where a kept SCIP index differs from the workspace in a few "
        "source files, index just those again (a quick picture after a save; "
        "the snapshot is linked to no commit)",
    )
    index.add_argument(
        "--record-keys",
        type=Path,
        help="Keep what identifies each record written here, so a later run "
        "with --replace-snapshot writes only the records that changed",
    )
    index.add_argument(
        "--replace-snapshot",
        help="Change this snapshot (written with --record-keys, needed by "
        "nothing else) into the new one in place; it is gone afterwards",
    )
    facts = commands.add_parser(
        "add-call-facts",
        help="Write the facts read around each call onto a stored snapshot's "
        "call links, without indexing it again",
    )
    facts.add_argument("workspace", type=Path, help="The snapshot's source")
    facts.add_argument("--repository-id", required=True)
    facts.add_argument("--snapshot", required=True)
    stores = commands.add_parser(
        "add-field-stores",
        help="Write whose object each field store goes into onto a stored "
        "snapshot's declarations, without indexing it again",
    )
    stores.add_argument("workspace", type=Path, help="The snapshot's source")
    stores.add_argument("--repository-id", required=True)
    stores.add_argument("--snapshot", required=True)
    sends = commands.add_parser(
        "add-channel-sends",
        help="Write a stored snapshot's Go channel sends as field writes, "
        "without indexing it again",
    )
    sends.add_argument("workspace", type=Path, help="The snapshot's source")
    sends.add_argument("--repository-id", required=True)
    sends.add_argument("--snapshot", required=True)
    wire = commands.add_parser(
        "add-wire-values",
        help="Link a stored snapshot's code that puts a named value in a "
        "message field to code in another language that branches on it, "
        "without indexing it again",
    )
    wire.add_argument("workspace", type=Path, help="The snapshot's source")
    wire.add_argument("--repository-id", required=True)
    wire.add_argument("--snapshot", required=True)
    snapshots = commands.add_parser(
        "snapshots", help="List complete snapshots and the commits they came from"
    )
    snapshots.add_argument("--repository-id", required=True)
    snapshots.add_argument("--commit", help="Full commit hash")
    snapshots.add_argument("--limit", type=int, default=20)
    snapshots.add_argument("--max-output-bytes", type=int, default=16000)
    diff = commands.add_parser("diff", help="Compare two complete snapshots")
    diff.add_argument("--repository-id", required=True)
    diff.add_argument("--base", required=True, help="Base snapshot ID")
    diff.add_argument("--head", required=True, help="Head snapshot ID")
    diff.add_argument(
        "--change",
        action="append",
        choices=(
            "nodes.added",
            "nodes.removed",
            "nodes.changed",
            "edges.added",
            "edges.removed",
        ),
        help="Repeat to list only these categories; all are always counted",
    )
    diff.add_argument("--limit", type=int, default=20)
    diff.add_argument("--max-output-bytes", type=int, default=16000)
    for name in (
        "search",
        "context",
        "structure",
        "callers",
        "callees",
        "bases",
        "subtypes",
        "members",
        "owner",
        "impact",
        "file-impact",
        "imports",
        "importers",
        "references",
        "implementations",
        "supertypes",
        "dependencies",
        "dependents",
        "explain-edge",
        "components",
        "file-components",
        "component-files",
        "component-requires",
        "component-required-by",
        "component-impact",
        "shared-tables",
        "contracts",
        "contract-impact",
        "call-sites",
        "snapshot",
        "cypher",
    ):
        q = commands.add_parser(name)
        q.add_argument("--repository-id", required=True)
        q.add_argument("--snapshot", required=True)
        if name not in {"explain-edge", "snapshot"}:
            q.add_argument("--limit", type=int, default=20)
        q.add_argument("--max-output-bytes", type=int, default=16000)
        if name in {"search", "cypher"}:
            q.add_argument("--query", required=True)
        if name == "contracts":
            q.add_argument("--query", default="", help="Name, path or qualified name")
            q.add_argument(
                "--kind",
                choices=(
                    "Datastore",
                    "DbColumn",
                    "DbTable",
                    "GraphqlField",
                    "GrpcMethod",
                    "HttpRoute",
                    "JsonRpcMethod",
                    "MessageDestination",
                ),
            )
        if name == "contract-impact":
            q.add_argument("--contract", required=True, help="Qualified name")
        if name in {
            "context",
            "structure",
            "imports",
            "importers",
            "dependencies",
            "dependents",
        }:
            q.add_argument("--file", required=True)
        if name in {"implementations", "supertypes"}:
            q.add_argument("--symbol", required=True, help="SCIP native symbol")
            q.add_argument("--file", help="Document scope for local SCIP symbols")
        if name == "references":
            q.add_argument("--symbol", required=True, help="SCIP native symbol")
            q.add_argument(
                "--file", help="Document scope; required for local SCIP symbols"
            )
            q.add_argument(
                "--after-reference-id",
                default="",
                help="Continue after this reference_id",
            )
        if name == "context":
            q.add_argument("--line", type=int)
            q.add_argument("--definition-id")
            q.add_argument("--native-symbol", help="SCIP symbol")
            q.add_argument("--source-offset", type=int, default=0)
            q.add_argument("--max-source-characters", type=int, default=1200)
        if name in {
            "callers",
            "callees",
            "bases",
            "subtypes",
            "members",
            "owner",
            "impact",
        }:
            q.add_argument("--symbol", required=True, help="Qualified name")
        if name == "file-impact":
            q.add_argument("--file", required=True)
        if name == "impact":
            q.add_argument(
                "--change",
                choices=("signature", "behaviour"),
                default="signature",
                help="What changes: its parameters or results (signature, "
                "default) or its body only (behaviour); sets each "
                "dependent's action",
            )
        if name in {"impact", "file-impact", "component-impact", "contract-impact"}:
            q.add_argument("--max-depth", type=int, default=3, help="1 to 5 hops")
            q.add_argument(
                "--offset",
                type=int,
                default=0,
                help="Skip this many dependents: a truncated answer's next_offset",
            )
        if name in {"impact", "file-impact", "contract-impact"}:
            q.add_argument(
                "--exclude-role",
                action="append",
                choices=("test", "example", "generated"),
                help="Repeat to leave out dependents in tests, examples or generated files",
            )
        if name in {
            "callers",
            "callees",
            "bases",
            "subtypes",
            "imports",
            "importers",
            "impact",
            "file-impact",
            "contract-impact",
        }:
            q.add_argument(
                "--evidence",
                action="append",
                choices=("resolved", "pattern_matched", "name_matched"),
                help="Repeat to keep only edges with these evidence types",
            )
        if name == "explain-edge":
            q.add_argument("--edge-id", required=True)
        if name == "call-sites":
            q.add_argument(
                "--name", required=True, help="Last name of the callee (param)"
            )
            q.add_argument("--file", help="Only calls written in this file")
            q.add_argument(
                "--target",
                help="Only calls of this declaration (qualified name or file:line)",
            )
        if name == "components":
            q.add_argument("--kind", help="Only components of this kind")
        if name == "file-components":
            q.add_argument("--file", required=True)
        if name in {"component-requires", "component-required-by", "component-impact"}:
            q.add_argument("--component", required=True, help="Qualified name")
            q.add_argument(
                "--evidence",
                action="append",
                choices=("resolved", "pattern_matched", "name_matched"),
                help="Repeat to keep only edges with these evidence types",
            )
        if name == "component-files":
            q.add_argument("--component", required=True, help="Qualified name")
            q.add_argument("--after-path", default="", help="Continue after this path")
        if name == "cypher":
            q.add_argument("--parameters", default="{}", help="JSON parameter object")
            q.add_argument(
                "--allow-database-scope",
                action="store_true",
                help="Explicitly permit raw reads of a dedicated snapshot database",
            )
    commands.add_parser(
        "map",
        help="What the stored graph holds, as the MCP server tells the agent at startup",
    )
    view = commands.add_parser(
        "view",
        help="Serve the system viewer (service map and line evidence) on this machine",
    )
    view.add_argument(
        "--port", type=int, default=8765, help="Loopback port (0 picks one)"
    )
    view.add_argument(
        "--app", type=Path, default=None, help="Directory of a built viewer app"
    )
    view.add_argument(
        "--open", action="store_true", help="Open the viewer in the default browser"
    )
    view.add_argument(
        "--plans",
        type=Path,
        default=None,
        help="Directory of plan files (*.json, as check-plan reads) to draw on the map",
    )
    view.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="[REPO=]DIR",
        help="Where a repository's source is read for the code pane (repeatable; a bare DIR is every repository's)",
    )
    view.add_argument(
        "--workspaces",
        action="append",
        default=[],
        metavar="DIR",
        help="Let a page that frames the viewer open any workspace under this "
        "folder (repeatable): it is shown as its repository, indexed the "
        "first time, and its source is read for the code pane",
    )
    view.add_argument(
        "--live",
        type=Path,
        default=None,
        metavar="DIR",
        help="Watch this workspace: index it again on every save and compare "
        "it with its HEAD commit (needs --repository-id; its source is read "
        "for the code pane too)",
    )
    view.add_argument(
        "--repository-id",
        default=None,
        help="The repository id --live indexes the workspace as",
    )
    view.add_argument(
        "--allow-merge",
        action="store_true",
        help="Let the person at the viewer merge a graph plan's draft (writes plan nodes)",
    )
    flows = commands.add_parser(
        "flows",
        help="Each flow (what a route, RPC or message starts) and what it "
        "reads, checks, writes, sends and answers",
    )
    flows.add_argument("--repository-id", required=True)
    flows.add_argument("--snapshot", required=True)
    flows.add_argument(
        "--flow",
        help="Only flows whose contract, starting declaration or file "
        "contains this text",
    )
    flows.add_argument("--format", choices=("text", "json"), default="text")
    flow_changes = commands.add_parser(
        "flow-changes",
        help="What a plan layer does to the flows: each flow it reaches, "
        "marked proven, blind, look here, added or removed",
    )
    flow_changes.add_argument("--layer", required=True)
    flow_changes.add_argument(
        "--written",
        help="A snapshot of the code written for the plan: give each flow the "
        "plan or the code changes a verdict (done, differs, missing, "
        "unplanned, left)",
    )
    flow_changes.add_argument("--format", choices=("text", "json"), default="text")
    down = commands.add_parser(
        "roll-down",
        help="What a change stated on an area, part, contract, table or flow "
        "implies: the flows it holds and the functions that take it, as plan steps",
    )
    down.add_argument("--repository-id", required=True)
    down.add_argument("--snapshot", required=True)
    down.add_argument(
        "--subject",
        required=True,
        help="An area, part, contract, table or column (name or qualified "
        "name), or a flow id",
    )
    down.add_argument(
        "--kind",
        required=True,
        choices=("shape", "range", "failure", "effects", "order", "input"),
    )
    down.add_argument(
        "--part", help="The parameter or request field a range or input is about"
    )
    down.add_argument("--format", choices=("text", "json"), default="text")
    radius = commands.add_parser(
        "blast-radius",
        help="Everything a change can reach, grouped by the entry points that run it",
    )
    radius.add_argument("--repository-id", required=True)
    radius.add_argument("--snapshot", required=True)
    radius.add_argument(
        "--subject",
        required=True,
        help="Qualified name, file:line, file path or contract (GET /api/x)",
    )
    radius.add_argument("--max-depth", type=int, default=30, help="1 to 30 hops")
    radius.add_argument("--max-entries", type=int, default=25)
    radius.add_argument("--exclude-tests", action="store_true")
    radius.add_argument("--max-groups", type=int, default=12)
    radius.add_argument(
        "--group",
        help="places: a component, or tests; entry_points: a group id",
    )
    radius.add_argument("--offset", type=int, default=0)
    radius.add_argument(
        "--view",
        choices=("places", "entry_points"),
        default="places",
        help="places: one line per place; entry_points: entry points by role",
    )
    radius.add_argument(
        "--failure",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Walk as a failure of the subject (default: for datastores, "
        "message destinations and services)",
    )
    radius.add_argument(
        "--guard",
        action="append",
        help="Repeatable. "
        + "A check (qualified name or file:line): list only what reaches "
        "the subject without passing through it",
    )
    plan = commands.add_parser(
        "check-plan",
        help="What a plan of typed edits misses: places that must change that no edit covers",
    )
    plan.add_argument("--repository-id", required=True)
    plan.add_argument("--snapshot", required=True)
    plan.add_argument(
        "--plan",
        required=True,
        type=Path,
        help='JSON file: {"edits": [{"op": "remove", "target": "pkg.f"}, ...]}',
    )
    plan.add_argument("--max-sites", type=int, default=50)
    for name, text in (
        (
            "plan-export",
            "A plan kept in the graph, one entry per place with its decision",
        ),
        (
            "plan-check",
            "What a plan leaves open; with --diff or --own-edits, the "
            "breaking contract changes buf and oasdiff find in a proposal",
        ),
        ("plan-log", "A plan's commits, oldest first"),
        (
            "plan-diff",
            "Steps and decisions changed between two branches or commits of a plan",
        ),
        ("plan-merge", "Accept a plan's draft: main moves to the draft's head"),
        (
            "plan-conform",
            "The merge gate: compare a newer snapshot with the plan's proposed code",
        ),
    ):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("--plan", required=True)
        if name in ("plan-export", "plan-log"):
            sub.add_argument("--branch", default="draft", choices=("draft", "main"))
        if name == "plan-export":
            sub.add_argument(
                "--format",
                default="json",
                choices=("json", "markdown", "places", "answer"),
                help="markdown: a design document with the plan's decisions; "
                "places: every place the plan changes, then the places still "
                "open; answer: the final answer written from the plan alone",
            )
            sub.add_argument(
                "--answer",
                type=Path,
                help="With --format answer: a draft whose named places are recorded in the plan first",
            )
        if name in ("plan-check", "plan-export"):
            if name == "plan-check":
                sub.add_argument("--report", action="store_true")
            sub.add_argument(
                "--diff",
                type=Path,
                help="A unified diff of proposed contract files, against "
                "DEEPTHOUGHT_WORKSPACE",
            )
            sub.add_argument(
                "--own-edits",
                action="store_true",
                help="The proposal is DEEPTHOUGHT_WORKSPACE's edits since HEAD",
            )
        if name == "plan-diff":
            sub.add_argument("--base", default="main")
            sub.add_argument("--head", default="draft")
        if name == "plan-merge":
            sub.add_argument("--person", required=True, help="Who accepts the plan")
        if name == "plan-conform":
            sub.add_argument(
                "--snapshot",
                required=True,
                help="Snapshot of the code after the change",
            )
    rules = commands.add_parser(
        "rules-set",
        help="Set a repository's architecture rules from a YAML or JSON file",
    )
    rules.add_argument("--repository-id", required=True)
    rules.add_argument("--file", required=True, type=Path)
    rules.add_argument("--person", default="person", help="Who sets the rules")
    rules = commands.add_parser(
        "rules-check",
        help="Check a snapshot against the architecture rules, with drift "
        "against the last snapshot checked (or --baseline)",
    )
    rules.add_argument("--repository-id", required=True)
    rules.add_argument("--snapshot", required=True)
    rules.add_argument("--baseline", help="A snapshot to compare with")
    gate = commands.add_parser(
        "gate-plan",
        help="Whether a diff carries out a plan: edits not done, changes not planned",
    )
    gate.add_argument("--repository-id", required=True)
    gate.add_argument("--snapshot", required=True)
    gate.add_argument("--plan", required=True, type=Path, help="As for check-plan")
    gate.add_argument(
        "--diff",
        required=True,
        type=Path,
        help="Unified diff of the implementation against the snapshot's source",
    )
    gate.add_argument(
        "--workspace",
        type=Path,
        help="The snapshot's source: also run the language checkers on the diff",
    )
    gate.add_argument("--max-items", type=int, default=50)
    return p


def index_scip(args, directory, packages=None):
    """Run the pinned SCIP indexers over an ``index`` run's files.

    Every run does this, whatever its tools. Returns the ``index_workspace``
    report, cut to the files the run analyzes, and the ingested indexes. A
    missing, failing or wrong-version indexer stops the run; each file without
    an index is named on stderr with the reason."""
    from ..analysis.adapters.languages.go.callgraph import start_early
    from ..analysis.tools.scip.indexers import IndexerFailure, index_for_analysis

    if args.language is None or "go" in args.language:
        # Before the indexers: the Go call graph needs only the packages,
        # and runs best while this process is small.
        start_early(args.workspace, args.include or ("*",), args.exclude or ())
    if getattr(args, "changed_only", False):
        from ..analysis.tools.scip.indexers import CHANGED_ONLY_VARIABLE

        os.environ[CHANGED_ONLY_VARIABLE] = "1"
    try:
        report, indexes = index_for_analysis(
            args.workspace,
            directory,
            repository_id=args.repository_id,
            languages=args.language,
            include=args.include,
            exclude=args.exclude,
            timeout=getattr(args, "indexer_timeout", None),
            packages_directory=packages,
        )
    except IndexerFailure as failure:
        _report_coverage(failure.report)
        raise
    if report is not None:
        _report_coverage(report)
    return report, indexes


def write_record_keys(path, snapshot_id, kept):
    """Keep the record keys of the snapshot just written (``--record-keys``)."""
    if "keys" not in kept:
        path.unlink(missing_ok=True)
        return
    nodes, edges = kept["keys"]
    staged = path.with_name(path.name + ".tmp")
    staged.write_text(
        json.dumps(
            {
                "snapshot_id": snapshot_id,
                "content_hash": kept["content_hash"],
                "nodes": {name: key.hex() for name, key in nodes.items()},
                "edges": edges,
            }
        )
    )
    staged.replace(path)


def read_record_keys(path, snapshot_id):
    """The kept record keys of ``snapshot_id`` (``GraphWriter.replace``'s
    ``previous``), or None when the file keeps another snapshot's or none."""
    try:
        kept = json.loads(path.read_text())
        if kept.get("snapshot_id") != snapshot_id:
            return None
        return {
            "snapshot_id": snapshot_id,
            "content_hash": kept["content_hash"],
            "nodes": {name: bytes.fromhex(key) for name, key in kept["nodes"].items()},
            "edges": kept["edges"],
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _report_coverage(report):
    for run in report["runs"]:
        if run["status"] != "indexed":
            print(
                f"{run['indexer']} {run['version']}: {run['status']} "
                f"({run['reason']})" + (f": {run['detail']}" if run["detail"] else ""),
                file=sys.stderr,
            )
        from ..analysis.tools.scip.indexers import missing_dependencies

        missing = missing_dependencies(run)
        if missing is not None:
            print(missing.message, file=sys.stderr)
    for path, entry in sorted(report["coverage"].items()):
        if entry["status"] != "covered":
            print(f"{path}: no SCIP index ({entry['reason']})", file=sys.stderr)
        elif entry.get("warning"):
            print(f"{path}: {entry['warning']}", file=sys.stderr)


async def execute(args):

    scip_report, scip_indexes, scratch, packages = None, [], None, None
    if args.command == "index" and args.exclude:
        # A pattern naming one of the workspace's folders leaves out what is
        # in it (``--exclude dist``), as .gitignore reads a folder's name.
        args.exclude = [
            *args.exclude,
            *(
                f"{pattern.rstrip('/')}/*"
                for pattern in args.exclude
                if Path(args.workspace, pattern).is_dir()
            ),
        ]
    if args.command == "index":
        from ..common.scratch import make_directory, remove_abandoned

        # Scratch left by killed runs can fill the disk this run needs.
        for path in remove_abandoned():
            print(f"removed abandoned scratch directory {path}", file=sys.stderr)
        directory = args.scip_output_dir
        if directory is None:
            directory = scratch = make_directory("deepthought-scip-")
        # The packages the indexers install serve the run's other tools.
        packages = make_directory("deepthought-packages-")
        try:
            scip_report, scip_indexes = index_scip(args, directory, packages)
        except BaseException:
            _remove(scratch)
            _remove(packages)
            raise
    try:
        return await _execute(args, scip_report, scip_indexes, packages)
    finally:
        _remove(scratch)
        _remove(packages)


class _Spilled:
    """A tool's output pickled to an unnamed temporary file until it is
    written."""

    def __init__(self, output):
        import pickle
        import tempfile

        self._file = tempfile.TemporaryFile(prefix="deepthought-output-")
        pickle.dump(output, self._file, protocol=pickle.HIGHEST_PROTOCOL)

    def load(self):
        import pickle

        with self._file as stream:
            stream.seek(0)
            return pickle.load(stream)


def _remove(directory):
    if directory is not None:
        import shutil

        shutil.rmtree(directory, ignore_errors=True)


async def _execute(args, scip_report, scip_indexes, packages=None):
    from ..storage.graph.connection import Neo4jConnectionManager

    config = connection_settings()
    manager = Neo4jConnectionManager(**config)
    driver = await manager.connect()
    try:
        if args.command == "index":
            from dataclasses import asdict
            from ..analysis.engine.tools import load_tools
            from ..analysis.engine.write_coordinator import WriteCoordinator

            from ..storage.graph.schema import setup_schema

            tool_registry = load_tools()

            await setup_schema(driver, database=config["database"])
            names = args.tool or list(DEFAULT_TOOLS)
            if len(names) != len(set(names)):
                raise ValueError("Each AnalysisTool may occur once")
            if len(names) > 1 and not args.snapshot and names[0] != "tree-sitter":
                raise ValueError("Multiple tools require --snapshot graph revision")
            from ..core.revisions import CommitLink, commit_link, head_commit

            # Read HEAD before any file so a commit that moves mid-run is caught.
            commit_before = head_commit(args.workspace)
            outputs, failed_tools = [], []
            if (
                args.previous_artifact or args.write_artifact
            ) and "tree-sitter" not in names:
                raise ValueError("Analysis artifacts belong to the tree-sitter tool")
            earlier = None
            if args.previous_artifact is not None:
                from .cli import _read_artifact
                from ..core.models import AnalysisResult

                earlier = AnalysisResult.from_json(
                    _read_artifact(
                        args.previous_artifact, args.max_artifact_bytes
                    ).decode("utf-8")
                )
            analysis = reuse = None
            if args.scip_index is not None and "scip" not in names:
                raise ValueError("--scip-index belongs to the scip tool")
            if args.max_files is not None and "data-contracts" not in names:
                raise ValueError("--max-files belongs to the data-contracts tool")
            if args.replace_snapshot is not None and args.record_keys is None:
                raise ValueError("--replace-snapshot needs --record-keys")
            replace = (
                read_record_keys(args.record_keys, args.replace_snapshot)
                if args.replace_snapshot is not None
                else None
            )
            kept = {}

            def keep_keys(payload, fingerprint):
                from ..storage.graph.writer import record_keys

                kept["keys"], kept["content_hash"] = record_keys(payload), fingerprint

            def make_tool(name):
                tool = tool_registry.get_tool(
                    name,
                    args.workspace,
                    **(
                        {
                            "index_paths": args.scip_index
                            or [
                                run["index"]
                                for run in (scip_report or {"runs": []})["runs"]
                                if run["status"] == "indexed"
                            ]
                        }
                        if name == "scip"
                        else {"max_files": args.max_files}
                        if name == "data-contracts" and args.max_files is not None
                        else {}
                    ),
                )
                if tool is None:
                    raise ValueError("Unknown AnalysisTool: " + name)
                return tool

            async def analyze(name, tool):
                # The indexes this run ingested once serve every tool that
                # resolves names through them.
                options = (
                    {
                        "previous": earlier,
                        "scip_indexes": scip_indexes,
                        "packages_directory": packages,
                    }
                    if name == "tree-sitter"
                    else {"scip_indexes": scip_indexes, "packages_directory": packages}
                    if name == "service-contracts"
                    else {"scip_indexes": scip_indexes}
                    if name == "data-contracts"
                    else {}
                )
                try:
                    if not await tool.check_availability():
                        raise ValueError("Requested AnalysisTool is unavailable")
                    return await tool.analyze(
                        args.repository_id,
                        languages=set(args.language) if args.language else None,
                        file_patterns=args.include,
                        skip_patterns=args.exclude,
                        **options,
                    )
                finally:
                    await tool.cleanup()

            from ..common.tool_processes import (
                affordable_children,
                fork_analysis,
                tool_processes,
            )

            for name in names:
                make_tool(name)
            # Every tool after the first reads only the workspace and the
            # indexes ingested above, never another tool's facts: each runs
            # in a process of its own, forked once the indexes are in memory,
            # side by side with the first (as many as $DEEPTHOUGHT_TOOL_
            # PROCESSES and the memory available allow; any left over run here
            # after the first).
            later = names[1 : tool_processes()]
            forked = {
                name: fork_analysis(lambda n=name: analyze(n, make_tool(n)))
                for name in later[: affordable_children(len(later))]
            }
            if forked:
                gc.unfreeze()
            try:
                for name in names:
                    try:
                        if name in forked:
                            output = await asyncio.to_thread(forked[name].result)
                            if output is None:
                                # Stopped by a signal (most likely the kernel,
                                # for memory): run again here, alone.
                                output = await analyze(name, make_tool(name))
                        else:
                            tool = make_tool(name)
                            output = await analyze(name, tool)
                            if name == "tree-sitter":
                                # The analysis itself is kept only to be
                                # written as an artifact.
                                analysis, reuse = (
                                    tool.last_analysis
                                    if args.write_artifact is not None
                                    else None,
                                    dict(tool.last_reuse),
                                )
                            # A tool keeps the facts it read (last_facts);
                            # only its output is written.
                            del tool
                        # A finished output waits on disk while the later
                        # tools run, so their memory does not stack on it.
                        outputs.append(
                            _Spilled(output) if name != names[-1] else output
                        )
                        del output
                    except Exception as error:
                        # The source graph (the first tool) is what every other
                        # tool's facts attach to; any other tool that crashes
                        # leaves its facts out and is named in the snapshot.
                        if name == names[0] or len(names) == 1:
                            raise
                        logger.exception("AnalysisTool %s failed", name)
                        failed_tools.append(
                            {
                                "tool": name,
                                "error": f"{getattr(error, 'kind', type(error).__name__)}: {error}",
                            }
                        )
            finally:
                for child in forked.values():
                    child.stop()
            # The ingested indexes served the tools; the write needs only
            # their outputs, so it reuses that memory.
            scip_indexes.clear()
            gc.collect()
            outputs = [o.load() if isinstance(o, _Spilled) else o for o in outputs]
            coordinator = WriteCoordinator(
                driver, args.workspace, database=config["database"]
            )
            snapshot = args.snapshot
            if snapshot is None and len(outputs) > 1:
                # The source analysis names the revision every tool's facts
                # belong to.
                snapshot = outputs[0].metadata.custom_metrics["snapshot_id"]
            files = {
                node.properties["path"]
                for output in outputs
                for node in output.nodes
                if "File" in node.labels and "path" in node.properties
            }
            if len(outputs) == 1 and not args.snapshot and not failed_tools:
                result = await coordinator.write_tool_output(
                    names[0], outputs[0], args.repository_id
                )
            else:
                result = await coordinator.write_outputs(
                    outputs,
                    args.repository_id,
                    snapshot_id=snapshot,
                    failed_tools=failed_tools,
                    # A revision read from the source names the source, not
                    # the facts: a changed engine publishes beside it.
                    distinct_on_conflict=args.snapshot is None,
                    on_prepared=keep_keys if args.record_keys is not None else None,
                    replace=replace,
                    # Combined, the outputs are not needed here again: their
                    # memory serves the write.
                    release=True,
                )
            if not result.success:
                raise ValueError(
                    "Graph import did not complete: " + "; ".join(result.errors)
                )
            partial = any(
                run.get("changed_only") for run in (scip_report or {"runs": []})["runs"]
            )
            link = (
                # Facts from an index made partly of an earlier one are not
                # the commit's: such a snapshot stays unlinked.
                CommitLink(commit_before, False, "changed_files_indexed_alone")
                if partial
                else commit_link(args.workspace, files, commit_before)
                if files
                else CommitLink(commit_before, False, "no_analyzed_files")
            )
            if link.linked:
                await coordinator.link_commit(
                    args.repository_id, result.snapshot_id, link.commit
                )
            if args.write_artifact is not None:
                args.write_artifact.write_text(analysis.to_json() + "\n")
            if args.record_keys is not None:
                write_record_keys(args.record_keys, result.snapshot_id, kept)
            report = {**asdict(result), "source_revision": link.to_dict()}
            if replace is not None:
                # Whether the earlier snapshot was changed into this one.
                report["replaced"] = (
                    replace["snapshot_id"] if result.stats.nodes_updated else None
                )
            if failed_tools:
                report["failed_tools"] = failed_tools
            if earlier is not None:
                report["reuse"] = reuse
            if scip_report is not None:
                report["scip"] = {
                    "runs": scip_report["runs"],
                    "uncovered": {
                        path: entry["reason"]
                        for path, entry in scip_report["coverage"].items()
                        if entry["status"] != "covered"
                    },
                    "covered": sum(
                        entry["status"] == "covered"
                        for entry in scip_report["coverage"].values()
                    ),
                }
            return report
        if args.command == "add-call-facts":
            from ..analysis.engine.post_processing.call_facts import add_call_facts

            return await add_call_facts(
                driver,
                args.repository_id,
                args.snapshot,
                args.workspace,
                database=config["database"],
            )
        if args.command == "add-field-stores":
            from ..analysis.engine.post_processing.field_store_facts import (
                add_field_stores,
            )

            return await add_field_stores(
                driver,
                args.repository_id,
                args.snapshot,
                args.workspace,
                database=config["database"],
            )
        if args.command == "add-channel-sends":
            from ..analysis.engine.post_processing.channel_sends import (
                add_channel_sends,
            )

            return await add_channel_sends(
                driver,
                args.repository_id,
                args.snapshot,
                args.workspace,
                database=config["database"],
            )
        if args.command == "add-wire-values":
            from ..analysis.engine.post_processing.wire_values import add_wire_values

            return await add_wire_values(
                driver,
                args.repository_id,
                args.snapshot,
                args.workspace,
                database=config["database"],
            )
        from ..query.service import GraphQueryService

        service = GraphQueryService(
            driver,
            database=config["database"],
            observer=query_observer(),
            workspace=workspace_setting(),
        )
        if args.command == "diff":
            return await service.diff_snapshots(
                args.repository_id,
                base_snapshot_id=args.base,
                head_snapshot_id=args.head,
                changes=args.change,
                limit=args.limit,
                max_output_bytes=args.max_output_bytes,
            )
        if args.command == "snapshots":
            return await service.list_snapshots(
                args.repository_id,
                commit=args.commit,
                limit=args.limit,
                max_output_bytes=args.max_output_bytes,
            )
        if args.command == "explain-edge":
            return await service.explain_edge(
                args.edge_id,
                args.repository_id,
                snapshot_id=args.snapshot,
                max_output_bytes=args.max_output_bytes,
            )
        if args.command == "snapshot":
            return await service.describe_snapshot(
                args.repository_id,
                snapshot_id=args.snapshot,
                max_output_bytes=args.max_output_bytes,
            )
        if args.command == "view":
            return await _serve_view(args, driver, config["database"])
        if args.command == "map":
            from ..query.graph_map import graph_map

            return {"map": await graph_map(service)}
        if args.command == "check-plan":
            return await service.check_plan(
                args.plan.read_text(),
                args.repository_id,
                snapshot_id=args.snapshot,
                max_sites=args.max_sites,
            )
        if args.command.startswith("plan-"):
            from ..planning import loop as plan_loop

            if args.command == "plan-export" and args.format == "markdown":
                return {
                    "markdown": await plan_loop.export_markdown(
                        service, args.plan, args.branch
                    )
                }
            if args.command == "plan-export" and args.format == "answer":
                if args.answer:
                    # A draft given here is checked first, as checkPlan
                    # does: each place it names is recorded in the plan.
                    await plan_loop.check_plan(
                        service, args.plan, answer=args.answer.read_text()
                    )
                return {
                    "answer": plan_loop.final_answer(
                        await plan_loop.export_plan(service, args.plan, args.branch)
                    )
                }
            if args.command == "plan-export" and args.format == "places":
                return {
                    "places": plan_loop.places_text(
                        await plan_loop.export_plan(service, args.plan, args.branch)
                    )
                }
            if args.command == "plan-export":
                return await plan_loop.export_plan(
                    service,
                    args.plan,
                    args.branch,
                    diff=args.diff.read_text() if args.diff else None,
                    own_edits=args.own_edits,
                )
            if args.command == "plan-check":
                return await plan_loop.check_plan(
                    service,
                    args.plan,
                    report=args.report,
                    diff=args.diff.read_text() if args.diff else None,
                    own_edits=args.own_edits,
                )
            if args.command == "plan-log":
                return {
                    "commits": await plan_loop.log_plan(service, args.plan, args.branch)
                }
            if args.command == "plan-diff":
                return await plan_loop.diff_plan(
                    service, args.plan, args.base, args.head
                )
            if args.command == "plan-conform":
                return await plan_loop.conform_plan(service, args.plan, args.snapshot)
            return await plan_loop.merge_plan(service, args.plan, args.person)
        if args.command in ("rules-set", "rules-check"):
            from ..planning import arch_rules

            if args.command == "rules-set":
                return await arch_rules.set_rules(
                    service,
                    args.repository_id,
                    args.file.read_text(),
                    person=args.person,
                )
            return await arch_rules.check_rules(
                service, args.repository_id, args.snapshot, baseline=args.baseline
            )
        if args.command == "gate-plan":
            return await service.gate_plan(
                args.plan.read_text(),
                args.diff.read_text(),
                args.repository_id,
                snapshot_id=args.snapshot,
                workspace=args.workspace,
                max_items=args.max_items,
            )
        if args.command == "flows":
            found = await service.get_flows(
                args.repository_id, snapshot_id=args.snapshot, subject=args.flow
            )
            if args.format == "json":
                return found
            from ..query.shape.cards import cards_text

            return {"flows": cards_text(found)}
        if args.command == "flow-changes" and args.written:
            from ..planning.layer_checks import flow_check

            found = await flow_check(service, args.layer, args.written)
            if args.format == "json":
                return found
            from ..query.shape.versus import versus_text

            return {"flow_check": versus_text(found)}
        if args.command == "flow-changes":
            from ..planning.layer_checks import flow_changes

            found = await flow_changes(service, args.layer)
            if args.format == "json":
                return found
            from ..query.shape.cards import changes_text

            return {"flow_changes": changes_text(found)}
        if args.command == "roll-down":
            found = await service.roll_down(
                args.subject,
                args.kind,
                args.repository_id,
                snapshot_id=args.snapshot,
                part=args.part,
            )
            if args.format == "json":
                return found
            from ..query.shape.down import roll_down_text

            return {"roll_down": roll_down_text(found)}
        if args.command == "blast-radius":
            return await service.get_blast_radius(
                args.subject,
                args.repository_id,
                snapshot_id=args.snapshot,
                max_depth=args.max_depth,
                max_entries=args.max_entries,
                exclude_tests=args.exclude_tests,
                max_groups=args.max_groups,
                group=args.group,
                offset=args.offset,
                view=args.view,
                failure=args.failure,
                guard=args.guard,
            )
        kwargs = dict(
            snapshot_id=args.snapshot,
            limit=args.limit,
            max_output_bytes=args.max_output_bytes,
        )
        if args.command == "search":
            return await service.search_elements(
                args.query, args.repository_id, **kwargs
            )
        if args.command == "context":
            return await service.get_code_context(
                args.file,
                args.repository_id,
                line_number=args.line,
                definition_id=args.definition_id,
                native_symbol=args.native_symbol,
                source_offset=args.source_offset,
                max_source_characters=args.max_source_characters,
                **kwargs,
            )
        if args.command == "structure":
            return await service.get_file_structure(
                args.file, args.repository_id, **kwargs
            )
        if args.command == "references":
            return await service.get_references(
                args.symbol,
                args.repository_id,
                file_path=args.file,
                after_reference_id=args.after_reference_id,
                **kwargs,
            )
        if args.command in {"impact", "file-impact"}:
            if args.command == "impact":
                method, subject = service.get_impact, args.symbol
                kwargs["change"] = args.change
            else:
                method, subject = service.get_file_impact, args.file
            return await method(
                subject,
                args.repository_id,
                max_depth=args.max_depth,
                evidence_types=args.evidence,
                offset=args.offset,
                exclude_roles=args.exclude_role,
                **kwargs,
            )
        if args.command in {"members", "owner"}:
            method = (
                service.get_members if args.command == "members" else service.get_owner
            )
            return await method(args.symbol, args.repository_id, **kwargs)
        if args.command in {"implementations", "supertypes"}:
            method = (
                service.get_implementations
                if args.command == "implementations"
                else service.get_supertypes
            )
            return await method(
                args.symbol, args.repository_id, file_path=args.file, **kwargs
            )
        if args.command == "components":
            return await service.list_components(
                args.repository_id, kind=args.kind, **kwargs
            )
        if args.command == "file-components":
            return await service.get_file_components(
                args.file, args.repository_id, **kwargs
            )
        if args.command in {"component-requires", "component-required-by"}:
            return await service.get_component_dependencies(
                args.component,
                args.repository_id,
                incoming=args.command == "component-required-by",
                evidence_types=args.evidence,
                **kwargs,
            )
        if args.command == "component-impact":
            return await service.get_component_impact(
                args.component,
                args.repository_id,
                max_depth=args.max_depth,
                evidence_types=args.evidence,
                offset=args.offset,
                **kwargs,
            )
        if args.command == "contracts":
            return await service.search_contracts(
                args.query, args.repository_id, kind=args.kind, **kwargs
            )
        if args.command == "contract-impact":
            return await service.get_contract_impact(
                args.contract,
                args.repository_id,
                max_depth=args.max_depth,
                evidence_types=args.evidence,
                offset=args.offset,
                exclude_roles=args.exclude_role,
                **kwargs,
            )
        if args.command == "shared-tables":
            return await service.get_shared_tables(args.repository_id, **kwargs)
        if args.command == "call-sites":
            return await service.get_call_sites(
                args.name,
                args.repository_id,
                file_path=args.file,
                target=args.target,
                **kwargs,
            )
        if args.command == "component-files":
            return await service.get_component_files(
                args.component,
                args.repository_id,
                after_path=args.after_path,
                **kwargs,
            )
        if args.command in {"dependencies", "dependents"}:
            method = (
                service.get_file_dependencies
                if args.command == "dependencies"
                else service.get_file_dependents
            )
            return await method(args.file, args.repository_id, **kwargs)
        if args.command in {
            "callers",
            "callees",
            "bases",
            "subtypes",
            "imports",
            "importers",
        }:
            method = {
                "callers": service.get_function_callers,
                "callees": service.get_function_calls,
                "bases": service.get_base_types,
                "subtypes": service.get_subtypes,
                "imports": service.get_file_imports,
                "importers": service.get_file_importers,
            }[args.command]
            subject = (
                args.file if args.command in {"imports", "importers"} else args.symbol
            )
            return await method(
                subject, args.repository_id, evidence_types=args.evidence, **kwargs
            )
        parameters = json.loads(args.parameters)
        if not isinstance(parameters, dict):
            raise ValueError("Cypher parameters must be a JSON object")
        return await service.query_cypher(
            args.query,
            parameters,
            args.repository_id,
            allow_database_scope=args.allow_database_scope,
            **kwargs,
        )
    finally:
        await manager.close()


async def _serve_view(args, driver, database):
    from .viewer.maps.system import SystemViews
    from .viewer.server import APP_DIR, serve
    from .viewer.source import source_roots

    def ready(url):
        print(f"DeepThought viewer at {url} (Ctrl+C stops it)", file=sys.stderr)
        if args.open:
            import webbrowser

            webbrowser.open(url)

    sources = source_roots(args.source)
    live = None
    if args.live is not None:
        from .viewer.changes.live import for_store

        if not args.repository_id:
            raise ValueError("--live needs --repository-id")
        live = for_store(driver, database, args.live, args.repository_id)
        sources.setdefault(args.repository_id, live.workspace)
    views = SystemViews(
        driver,
        database=database,
        plans=args.plans,
        merging=args.allow_merge,
        sources=sources,
    )
    views.live = live
    workspaces = None
    if args.workspaces:
        from .viewer.changes.workspaces import Workspaces

        async def indexed():
            return [r["repo_url"] for r in await views.repositories()]

        workspaces = Workspaces(
            args.workspaces, repositories=indexed, sources=views.sources
        )
    try:
        await serve(
            views,
            port=args.port,
            app_dir=args.app or APP_DIR,
            ready=ready,
            live=live,
            workspaces=workspaces,
        )
    except asyncio.CancelledError:
        pass
    return {"status": "stopped"}


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        result = asyncio.run(execute(args))
        fmt = getattr(args, "format", None)
        if fmt in ("markdown", "places") and fmt in result:
            # A design document or place list is printed as itself.
            sys.stdout.write(result[fmt])
            return 0
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
        return 0
    except KeyboardInterrupt:
        # The viewer runs until it is stopped.
        return 0
    except ImportError:
        print(
            "Provision the deepthought-analysis-engine[neo4j] extra first.",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:
        # Do not emit driver exceptions: their connection configuration can carry secrets.
        message = (
            str(exc)
            if isinstance(exc, ValueError)
            else f"Graph operation failed ({type(exc).__name__})"
        )
        password = os.environ.get("DEEPTHOUGHT_NEO4J_PASSWORD")
        if password:
            message = message.replace(password, "[redacted]")
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
