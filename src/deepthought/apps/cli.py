"""Machine-readable local analysis; 0 success, 1 incomplete, 2 invalid input."""

import argparse
import json
import os
import signal
import stat
import sys
from threading import Event

from ..analysis.engine.consistency import check_source_consistency
from ..analysis.engine.orchestrator import (
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_BYTES,
    analyze_repository,
)
from ..analysis.tools.tree_sitter.syntax import DEFAULT_LANGUAGES
from ..analysis.tools.scip.ingest import ingest_scip
from ..analysis.engine.composition import GraphSnapshot, compose_graph
from ..analysis.engine.snapshot_query import QueryRequest, query_graph
from ..core.models import AnalysisResult


def _read_artifact(path, max_bytes):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("Artifact must be a regular file")
        content = source.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ValueError("Artifact byte budget exceeded")
    return content


def load_artifacts(args):
    if min(args.max_artifacts, args.max_artifact_bytes, args.max_total_bytes) < 1:
        raise ValueError("Artifact limits must be positive")
    if len(args.artifacts) > args.max_artifacts:
        raise ValueError("Too many analysis artifacts")
    results, total_bytes = [], 0
    for path in args.artifacts:
        content = _read_artifact(
            path, min(args.max_artifact_bytes, args.max_total_bytes - total_bytes)
        )
        total_bytes += len(content)
        results.append(AnalysisResult.from_json(content.decode("utf-8")))
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="deepthought")
    subcommands = parser.add_subparsers(dest="command", required=True)
    analyze = subcommands.add_parser(
        "analyze", help="Extract named source declarations locally"
    )
    analyze.add_argument("workspace")
    analyze.add_argument("--repository-id", required=True)
    analyze.add_argument(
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
    analyze.add_argument("--include", action="append")
    analyze.add_argument("--exclude", action="append", default=[])
    analyze.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES)
    analyze.add_argument("--max-file-bytes", type=int, default=2_000_000)
    analyze.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    analyze.add_argument(
        "--previous",
        help="Earlier analysis artifact whose unchanged files need no parsing",
    )
    analyze.add_argument("--max-artifact-bytes", type=int, default=50_000_000)
    ingest = subcommands.add_parser(
        "ingest-scip", help="Read a supplied SCIP artifact; no indexer execution"
    )
    ingest.add_argument("index")
    ingest.add_argument("--repository-id", required=True)
    ingest.add_argument("--max-index-bytes", type=int, default=50_000_000)
    ingest.add_argument(
        "--default-position-encoding",
        choices=("utf-8", "utf-16", "utf-32"),
        help="Coordinate encoding for documents whose index leaves it unspecified",
    )
    ingest.add_argument(
        "--path-prefix",
        default="",
        help="Map index-relative paths under this workspace-relative directory",
    )
    indexer = subcommands.add_parser(
        "index-typescript",
        help="Run a provisioned scip-typescript and write a source-bound index",
    )
    indexer.add_argument("workspace")
    indexer.add_argument("--node", required=True, help="Node.js executable")
    indexer.add_argument(
        "--indexer", required=True, help="scip-typescript entry script"
    )
    indexer.add_argument("--output", help="Index path, default workspace/index.scip")
    indexer.add_argument("--timeout", type=int, default=180)
    scip_index = subcommands.add_parser(
        "index-scip",
        help="Run the pinned SCIP indexers for each language and report coverage",
    )
    scip_index.add_argument("workspace")
    scip_index.add_argument(
        "--output-dir", required=True, help="Directory for indexes and receipts"
    )
    scip_index.add_argument(
        "--language",
        action="append",
        choices=("go", "javascript", "python", "typescript"),
    )
    scip_index.add_argument("--project-name")
    scip_index.add_argument(
        "--timeout",
        type=int,
        help="Seconds each indexer may run (default: $DEEPTHOUGHT_INDEXER_TIMEOUT, "
        "else 600 plus 0.5 per source file)",
    )
    subcommands.add_parser(
        "indexers", help="List the pinned SCIP indexers and whether each is installed"
    )
    edit = subcommands.add_parser(
        "check-edit",
        help="Type-check a unified diff against a workspace and list what it breaks",
    )
    edit.add_argument("workspace")
    edit.add_argument("diff", help="Unified diff file, or - for standard input")
    edit.add_argument("--timeout", type=int, default=900)
    compose = subcommands.add_parser(
        "compose",
        help="Compose supplied analysis JSON artifacts into a local reference graph",
    )
    compose.add_argument("artifacts", nargs="+")
    compose.add_argument("--max-artifact-bytes", type=int, default=50_000_000)
    compose.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    compose.add_argument("--max-artifacts", type=int, default=100)
    query = subcommands.add_parser("query", help="Query a supplied graph JSON artifact")
    query.add_argument("graph")
    query.add_argument("--repository-id", required=True)
    query.add_argument(
        "--operation",
        required=True,
        choices=("definitions", "references", "dependencies"),
    )
    query.add_argument("--symbol")
    query.add_argument("--file")
    query.add_argument("--limit", type=int, default=20)
    query.add_argument("--max-output-bytes", type=int, default=32_768)
    query.add_argument("--max-artifact-bytes", type=int, default=50_000_000)
    check = subcommands.add_parser(
        "check-source", help="Compare recorded source files with a workspace"
    )
    check.add_argument("workspace")
    check.add_argument("analysis")
    check.add_argument("--repository-id", required=True)
    check.add_argument("--max-artifact-bytes", type=int, default=50_000_000)
    check.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES)
    check.add_argument("--max-file-bytes", type=int, default=2_000_000)
    check.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    check.add_argument("--max-output-bytes", type=int, default=32_768)
    args = parser.parse_args(argv)
    cancel = Event()
    previous = {}
    if args.command in {"analyze", "check-source"}:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda _sig, _frame: cancel.set())
    try:
        if args.command == "indexers":
            from ..analysis.tools.scip.indexers import requirements

            listed = requirements()
            print(json.dumps(listed, sort_keys=True))
            return 0 if all(item["installed"] for item in listed) else 1
        if args.command == "check-edit":
            from ..planning.edit_check import check_edit

            if args.diff == "-":
                text = sys.stdin.read()
            else:
                with open(args.diff, encoding="utf-8") as handle:
                    text = handle.read()
            report = check_edit(args.workspace, text, timeout=args.timeout)
            print(json.dumps(report, sort_keys=True))
            for check in report["checks"]:
                if check["status"] != "checked":
                    print(
                        f"{check['language']} {check['project']}: {check['status']}"
                        f" ({check['reason']})",
                        file=sys.stderr,
                    )
            # 0: nothing breaks; 1: breaks; 3: a check could not run.
            if not report["complete"]:
                return 3
            return 1 if report["breaks"] else 0
        if args.command == "index-scip":
            from ..analysis.tools.scip.indexers import index_workspace

            report = index_workspace(
                args.workspace,
                args.output_dir,
                languages=tuple(
                    args.language or ("python", "typescript", "javascript", "go")
                ),
                project_name=args.project_name,
                timeout=args.timeout,
            )
            print(json.dumps(report, sort_keys=True))
            for run in report["runs"]:
                if run["status"] != "indexed":
                    print(
                        f"{run['indexer']}: {run['status']} ({run['reason']})"
                        + (f": {run['detail']}" if run["detail"] else ""),
                        file=sys.stderr,
                    )
            from ..analysis.tools.scip.indexers import failed_files

            for path, entry in sorted(report["coverage"].items()):
                if entry["status"] != "covered":
                    print(f"{path}: no SCIP index ({entry['reason']})", file=sys.stderr)
                elif entry.get("warning"):
                    print(f"{path}: {entry['warning']}", file=sys.stderr)
            # A missing or failing indexer is an error; a file no compiler can
            # index (no go.mod, built on no platform) is reported, not fatal.
            return 3 if failed_files(report) else 0
        if args.command == "index-typescript":
            from ..analysis.tools.scip.indexing import index_typescript

            receipt = index_typescript(
                args.workspace,
                node=args.node,
                indexer=args.indexer,
                output=args.output,
                timeout=args.timeout,
            )
            print(json.dumps(receipt, sort_keys=True))
            return 0
        if args.command == "analyze":
            earlier = None
            if args.previous is not None:
                if args.max_artifact_bytes < 1:
                    raise ValueError("Artifact byte limit must be positive")
                earlier = AnalysisResult.from_json(
                    _read_artifact(args.previous, args.max_artifact_bytes).decode(
                        "utf-8"
                    )
                )
            reuse = {}
            result = analyze_repository(
                args.workspace,
                repository_id=args.repository_id,
                languages=tuple(args.language or DEFAULT_LANGUAGES),
                include=tuple(args.include or ("*",)),
                exclude=tuple(args.exclude),
                max_files=args.max_files,
                max_file_bytes=args.max_file_bytes,
                max_total_bytes=args.max_total_bytes,
                cancel_event=cancel,
                previous=earlier,
                reuse=reuse,
            )
            if earlier is not None:
                # The artifact on stdout is identical to a full run's.
                print(json.dumps({"reuse": reuse}, sort_keys=True), file=sys.stderr)
        elif args.command == "ingest-scip":
            result = ingest_scip(
                args.index,
                repository_id=args.repository_id,
                max_index_bytes=args.max_index_bytes,
                path_prefix=args.path_prefix,
                default_position_encoding=args.default_position_encoding,
            )
        elif args.command == "check-source":
            if (
                min(
                    args.max_artifact_bytes,
                    args.max_files,
                    args.max_file_bytes,
                    args.max_total_bytes,
                )
                < 1
            ):
                raise ValueError("Artifact, file and byte limits must be positive")
            if not 1024 <= args.max_output_bytes <= 32_768:
                raise ValueError("Output byte limit must be between 1024 and 32768")
            content = _read_artifact(args.analysis, args.max_artifact_bytes)
            try:
                source = AnalysisResult.from_json(content.decode("utf-8"))
            except RecursionError as exc:
                raise ValueError(
                    "Analysis artifact nesting exceeds parser limits"
                ) from exc
            if (
                not isinstance(source.snapshot_id, str)
                or not source.snapshot_id.strip()
            ):
                raise ValueError("Analysis snapshot identity must be a nonempty string")
            if source.repository_id != args.repository_id:
                raise ValueError("Analysis repository does not match --repository-id")
            result = check_source_consistency(
                args.workspace,
                source,
                max_files=args.max_files,
                max_file_bytes=args.max_file_bytes,
                max_total_bytes=args.max_total_bytes,
                cancel_event=cancel,
            )
        elif args.command == "compose":
            result = compose_graph(load_artifacts(args))
        else:
            request = QueryRequest(
                args.operation,
                args.repository_id,
                symbol=args.symbol,
                file=args.file,
                limit=args.limit,
                max_output_bytes=args.max_output_bytes,
            )
            if args.max_artifact_bytes < 1:
                raise ValueError("Artifact byte limit must be positive")
            content = _read_artifact(args.graph, args.max_artifact_bytes)
            result = query_graph(
                GraphSnapshot.from_json(content.decode("utf-8")), request
            )
        output = result.to_json()
        if (
            args.command == "check-source"
            and len(output.encode("utf-8")) + 1 > args.max_output_bytes
        ):
            raise ValueError("Consistency output exceeds max_output_bytes")
    except (ValueError, OSError) as exc:
        print(f"deepthought: {exc}", file=sys.stderr)
        return 2
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(output)
    successful_status = "unchanged" if args.command == "check-source" else "succeeded"
    return 0 if result.status == successful_status else 1
