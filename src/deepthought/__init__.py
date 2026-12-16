"""Local source analysis. Importing the SDK does not load analyzer dependencies."""

import os as _os

if _os.environ.get("DEEPTHOUGHT_CODE_TRACE"):
    # A process the engine started while tracing what code a step runs.
    from .analysis.engine.code_trace import trace_child as _trace_child

    _trace_child()
elif _os.environ.get("DEEPTHOUGHT_REUSE_TOOL_OUTPUTS", "1") != "0":
    # Kept outputs name all the code this process runs, from import on
    # (``deepthought.evaluation`` reuses them unless this is set to 0).
    from .analysis.engine.code_trace import record_process as _record_process

    _record_process()

from .analysis.engine.consistency import SourceConsistency, check_source_consistency
from .analysis.engine.orchestrator import analyze_repository
from .core.models import AnalysisResult
from .analysis.engine.composition import GraphSnapshot, compose_graph
from ._version import __version__ as __version__
from .analysis.tools.scip.ingest import ingest_scip
from .analysis.engine.snapshot_query import QueryRequest, QueryResult, query_graph

__all__ = [
    "AnalysisResult",
    "SourceConsistency",
    "check_source_consistency",
    "GraphSnapshot",
    "analyze_repository",
    "ingest_scip",
    "compose_graph",
    "QueryRequest",
    "QueryResult",
    "query_graph",
]
