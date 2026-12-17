"""Port of WriteCoordinator: shared multi-tool graph and truthful write results.

Ordered primary/supplemental contributions retain the original intelligent merge
rules. One explicit graph revision is published atomically, adapting the legacy
incremental write lifecycle without inventing isolated per-tool graphs. The caller
attests that contributions belong together by selecting a graph revision; their
original source snapshots and semantic metadata remain recorded separately.
"""

from copy import copy, deepcopy
from dataclasses import dataclass, field
import json
import logging

from deepthought.analysis.engine.post_processing.declaration_binding import (
    bind_declarations,
)
from deepthought.analysis.tools.components.tool import (
    CHANGED_WITH,
    SHARES_CODE,
    bind_components,
    bind_contract_users,
    bind_table_hosts,
    bind_table_owners,
    bind_shared_settings,
)
from deepthought.analysis.tools.service_contracts.payloads.wire_fields import (
    bind_wire_fields,
)
from deepthought.analysis.tools.service_contracts.rpc.generated_fields import (
    bind_generated_fields,
)
from deepthought.analysis.engine.post_processing.saved_field_writes import (
    saved_field_writes,
)
from deepthought.core.tools.contracts import (
    NodeData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.storage.graph.writer import (
    BatchConfig,
    GraphWriter,
    WriteStats,
    _collector_paused,
)

logger = logging.getLogger(__name__)


@dataclass
class WriteCoordinatorConfig:
    batch_config: BatchConfig | None = None
    array_properties: tuple[str, ...] = (
        "analyzed_by",
        "tools_processed",
        "tags",
        "annotations",
    )
    prefer_longer_properties: tuple[str, ...] = (
        "description",
        "docstring",
        "comment",
        "documentation",
    )


@dataclass
class WriteResult:
    tool_name: str
    success: bool
    stats: WriteStats
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    snapshot_id: str | None = None
    contributions: list[dict] = field(default_factory=list)


def _semantic(metadata):
    value = metadata.to_dict()
    value.pop("timestamp", None)
    value.pop("execution_time_seconds", None)
    return value


def _unique(values):
    result = []
    seen = set()
    for value in values:
        key = json.dumps(value, sort_keys=True, allow_nan=False)
        if key not in seen:
            seen.add(key)
            result.append(deepcopy(value))
    return result


def _merge_properties(previous, incoming, config):
    """Original intelligent arrays/longer documentation/type and overwrite rules."""
    merged = deepcopy(previous)
    for key, value in incoming.items():
        if key in config.array_properties and isinstance(value, list):
            existing = merged.get(key)
            merged[key] = _unique(
                (existing if isinstance(existing, list) else []) + value
            )
        elif key in config.prefer_longer_properties:
            existing = merged.get(key)
            if isinstance(value, str) and len(value) > len(
                existing if isinstance(existing, str) else ""
            ):
                merged[key] = value
            elif key not in merged:
                merged[key] = deepcopy(value)
        elif key in {"type_annotation", "return_type"}:
            if value is not None or key not in merged:
                merged[key] = deepcopy(value)
        else:
            merged[key] = deepcopy(value)
    return merged


# Warnings that never make a run partial: left out of a rejection's reasons.
# An index made without some dependencies is named on the run (and on the
# startup map's call-graph line) but never decides its status.
_SETTLED_WARNINGS = (
    "dependencies_unavailable:",
    "dependency_left_out:",
    "grammar_gap:",
    "generated_file_skipped:",
    "outside_focus_syntax_error:",
    "sql_file_unread:",
    "template_source:",
)


def _reasons(warnings):
    reasons = [w for w in map(str, warnings) if not w.startswith(_SETTLED_WARNINGS)]
    return "; ".join(reasons[:10]) + (
        f" (and {len(reasons) - 10} more warnings)" if len(reasons) > 10 else ""
    )


def _own_containers(relationship):
    """A copy whose labels, matches and properties can be changed without
    changing the tool's output. Values inside them are shared: merging only
    ever replaces them (deep copies took most of a large graph's combine)."""
    rel = copy(relationship)
    rel.source_labels = list(relationship.source_labels)
    rel.target_labels = list(relationship.target_labels)
    rel.source_match = dict(relationship.source_match)
    rel.target_match = dict(relationship.target_match)
    rel.properties = dict(relationship.properties)
    return rel


# Ties between files read from history or text: kept only between files
# another tool puts in the graph.
_FILE_TIES = frozenset({CHANGED_WITH, SHARES_CODE})


def _history_on_present(output):
    """``output`` without the history ties to files it holds no node for."""
    present = {node.properties.get("qualified_name") for node in output.nodes}
    kept = [
        rel
        for rel in output.relationships
        if rel.type not in _FILE_TIES
        or (
            rel.source_match["qualified_name"] in present
            and rel.target_match["qualified_name"] in present
        )
    ]
    if len(kept) == len(output.relationships):
        return output
    return StandardizedOutput(output.nodes, kept, output.metadata)


def _combine(outputs, repo_url, snapshot_id, config, failed_tools=(), release=False):
    """The outputs as one graph revision: (StandardizedOutput, revision).
    ``release``: ``outputs`` (a list no one else holds the records of) is
    the caller's no more: each output's records are let go as soon as they
    are merged (its metadata stays), so the merged graph does not stand
    beside all of them."""
    # Millions of fresh acyclic records: a collection pass would walk them all.
    with _collector_paused():
        return _combine_paused(
            outputs, repo_url, snapshot_id, config, failed_tools, release
        )


def _combine_paused(outputs, repo_url, snapshot_id, config, failed_tools, release):
    if not outputs:
        raise ValueError("At least one AnalysisTool output is required")
    names = [output.metadata.tool_name for output in outputs]
    if len(names) != len(set(names)):
        raise ValueError("Each tool may contribute once per graph revision")
    for output in outputs:
        if (
            output.metadata.custom_metrics.get("analysis_status") != "succeeded"
            or output.metadata.errors
        ):
            # Name the tool and why, so the run can be fixed.
            raise ValueError(
                "Only successful complete analysis may be published; no contribution "
                f"was imported: {output.metadata.tool_name} "
                f"{output.metadata.custom_metrics.get('analysis_status')!r}"
                + (
                    ": " + "; ".join(map(str, output.metadata.errors[:5]))
                    if output.metadata.errors
                    # A partial run says why in its warnings.
                    else (": " + _reasons(output.metadata.warnings)).rstrip(": ")
                )
            )
        source = output.metadata.custom_metrics.get("snapshot_id")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Each tool contribution needs its original snapshot_id")
    if len(outputs) > 1 and snapshot_id is None:
        raise ValueError(
            "Multi-tool graph publication requires an explicit snapshot_id graph revision"
        )
    revision = (
        snapshot_id
        if snapshot_id is not None
        else outputs[0].metadata.custom_metrics["snapshot_id"]
    )
    if not isinstance(revision, str) or not revision.strip():
        raise ValueError("Graph revision snapshot_id must be nonempty")
    # Single output follows the same batch admission path without changing its
    # semantic fingerprint. It is not copied: the writer only reads it.
    if len(outputs) == 1 and snapshot_id is None:
        return _history_on_present(outputs[0]), revision
    nodes, edges = {}, {}
    for number, output in enumerate(outputs):
        source_snapshot = output.metadata.custom_metrics["snapshot_id"]
        for node in output.nodes:
            props = dict(node.properties)
            if props.get("repo_url", repo_url) != repo_url:
                raise ValueError("Node repository differs from selected import")
            if props.get("snapshot_id", source_snapshot) not in {
                source_snapshot,
                revision,
            }:
                raise ValueError("Node snapshot differs from its tool contribution")
            props.update(repo_url=repo_url, snapshot_id=revision)
            qname = props["qualified_name"]
            if qname in nodes:
                previous = nodes[qname]
                nodes[qname] = NodeData(
                    sorted(set(previous.labels) | set(node.labels)),
                    _merge_properties(previous.properties, props, config),
                )
            else:
                nodes[qname] = NodeData(list(node.labels), props)
        for relationship in output.relationships:
            rel = _own_containers(relationship)
            for match in (rel.source_match, rel.target_match):
                if match.get("repo_url", repo_url) != repo_url:
                    raise ValueError(
                        "Relationship repository differs from selected import"
                    )
                if match.get("snapshot_id", source_snapshot) not in {
                    source_snapshot,
                    revision,
                }:
                    raise ValueError(
                        "Relationship snapshot differs from its tool contribution"
                    )
                match.update(repo_url=repo_url, snapshot_id=revision)
            # Exact cross-tool duplicate relationships are one shared fact, not parallel edges.
            key = json.dumps(
                [
                    rel.type,
                    rel.source_match["qualified_name"],
                    rel.target_match["qualified_name"],
                    rel.properties,
                ],
                sort_keys=True,
                allow_nan=False,
            )
            if key in edges:
                previous = edges[key]
                for earlier, later in (
                    (previous.source_match, rel.source_match),
                    (previous.target_match, rel.target_match),
                ):
                    for field, value in later.items():
                        if field in earlier and earlier[field] != value:
                            raise ValueError(
                                "Conflicting relationship endpoint constraints"
                            )
                        earlier[field] = deepcopy(value)
                previous.source_labels = sorted(
                    set(previous.source_labels) | set(rel.source_labels)
                )
                previous.target_labels = sorted(
                    set(previous.target_labels) | set(rel.target_labels)
                )
                previous.create_missing_nodes = (
                    previous.create_missing_nodes and rel.create_missing_nodes
                )
            else:
                edges[key] = rel
        if release:
            outputs[number] = StandardizedOutput([], [], output.metadata)
            node = relationship = rel = output = None
    # History and shared-code ties only join files the graph holds: a file
    # no tool put in the graph keeps none.
    edges = {
        key: rel
        for key, rel in edges.items()
        if rel.type not in _FILE_TIES
        or (
            rel.source_match["qualified_name"] in nodes
            and rel.target_match["qualified_name"] in nodes
        )
    }
    # Indexer symbols bind to the parsed declarations they name (resolved).
    bindings, binding_counts = bind_declarations(nodes.values(), repo_url)
    for rel in bindings:
        for match in (rel.source_match, rel.target_match):
            match["snapshot_id"] = revision
        edges[
            (
                "HAS_AST_DECLARATION",
                rel.source_match["qualified_name"],
                rel.target_match["qualified_name"],
            )
        ] = rel
    # Files from every tool belong to their enclosing components (resolved).
    part_of, membership = bind_components(nodes.values(), repo_url)
    # A value several units share links only the units whose code reads
    # it, when the tool reading the code contributed.
    if "service-contracts" in names and not any(
        f.get("tool") == "service-contracts" for f in failed_tools
    ):
        dropped = {
            id(rel)
            for rel in bind_shared_settings(nodes.values(), list(edges.values()))
        }
        edges = {k: rel for k, rel in edges.items() if id(rel) not in dropped}
    # Field writes an ORM stores only on save, where the object never
    # reaches one (a field blanked before a reply).
    unsaved, saved_counts = saved_field_writes(nodes.values(), list(edges.values()))
    if unsaved:
        dropped = {id(rel) for rel in unsaved}
        edges = {k: rel for k, rel in edges.items() if id(rel) not in dropped}
    # Packages joined by the contracts between them (pattern matched).
    consumes, consumers = bind_contract_users(
        nodes.values(), list(edges.values()), repo_url
    )
    # Tables owned by the components whose code declares them (resolved).
    owns, ownership = bind_table_owners(nodes.values(), list(edges.values()), repo_url)
    # Tables held by the database a Compose service runs.
    hosts, hosting = bind_table_hosts(nodes.values(), repo_url)
    # Fields the two sides of a contract write and read under one name.
    wired, wiring = bind_wire_fields(nodes.values(), list(edges.values()), repo_url)
    # Members of generated protobuf types and the fields they come from.
    generated_fields, generating = bind_generated_fields(
        nodes.values(), list(edges.values()), repo_url
    )
    for rel in part_of + consumes + owns + hosts + wired + generated_fields:
        for match in (rel.source_match, rel.target_match):
            match["snapshot_id"] = revision
        edges.setdefault(
            json.dumps(
                [
                    rel.type,
                    rel.source_match["qualified_name"],
                    rel.target_match["qualified_name"],
                    rel.properties,
                ],
                sort_keys=True,
                allow_nan=False,
            ),
            rel,
        )
    contributions = [_semantic(output.metadata) for output in outputs]
    capabilities = sorted(
        {
            capability
            for output in outputs
            for capability in output.metadata.custom_metrics.get("capabilities", [])
        }
    )
    metadata = ToolExecutionMetadata(
        tool_name="+".join(names),
        tool_version="multi-tool-graph-v1",
        execution_time_seconds=sum(
            output.metadata.execution_time_seconds for output in outputs
        ),
        languages_processed=sorted(
            {lang for output in outputs for lang in output.metadata.languages_processed}
        ),
        files_processed=sum("File" in node.labels for node in nodes.values()),
        warnings=[
            warning for output in outputs for warning in output.metadata.warnings
        ],
        custom_metrics={
            "snapshot_id": revision,
            "analysis_status": "succeeded",
            "capabilities": capabilities,
            "tool_outputs": contributions,
            "source_binding": "caller_selected_graph_revision",
            "declaration_binding": binding_counts,
            **({"component_membership": membership} if part_of else {}),
            **({"component_contracts": consumers} if consumes else {}),
            **({"table_owners": ownership} if owns else {}),
            **({"table_hosts": hosting} if hosts else {}),
            **({"wire_fields": wiring} if wiring["fields_unplaced"] or wired else {}),
            **(
                {"generated_fields": generating}
                if generating["unplaced"] or generated_fields
                else {}
            ),
            **({"saved_field_writes": saved_counts} if saved_counts else {}),
            # Tools that crashed: the snapshot holds the others' facts.
            **(
                {"failed_tools": [dict(f) for f in failed_tools]}
                if failed_tools
                else {}
            ),
            "model_tokens": sum(
                output.metadata.custom_metrics["model_tokens"] for output in outputs
            )
            if all(
                type(output.metadata.custom_metrics.get("model_tokens")) is int
                and output.metadata.custom_metrics["model_tokens"] >= 0
                for output in outputs
            )
            else None,
        },
    )
    return StandardizedOutput(
        list(nodes.values()), list(edges.values()), metadata
    ), revision


class WriteCoordinator:
    def __init__(self, neo4j_driver, repo_path=None, config=None, *, database="neo4j"):
        self.neo4j_driver = neo4j_driver
        self.repo_path = repo_path
        self.config = config or WriteCoordinatorConfig()
        self.graph_writer = GraphWriter(
            neo4j_driver, self.config.batch_config, database=database
        )
        self._write_history = []

    async def write_tool_output(self, tool_name, output, repo_url, *, on_prepared=None):
        """Compatibility entry point; single contributions use batch publication."""
        if output.metadata.tool_name != tool_name:
            stats = WriteStats(
                errors=["Tool identity differs from output metadata"],
                snapshot_id=output.metadata.custom_metrics.get("snapshot_id"),
            )
            result = WriteResult(
                tool_name,
                False,
                stats,
                list(stats.errors),
                snapshot_id=stats.snapshot_id,
            )
            self._write_history.append(result)
            return result
        return await self.write_outputs([output], repo_url, on_prepared=on_prepared)

    async def write_outputs(
        self,
        outputs,
        repo_url,
        *,
        snapshot_id=None,
        failed_tools=(),
        distinct_on_conflict=False,
        on_prepared=None,
        replace=None,
        release=False,
    ):
        """Atomically publish ordered primary/supplemental outputs as one graph.

        Multi-tool callers must provide a graph revision; per-tool source snapshots
        remain metadata, not separate graphs. Any failed/partial contribution or
        unresolved endpoint rejects the whole publication. ``failed_tools``
        ([{"tool", "error"}]) names tools that crashed before giving an
        output; the snapshot records them. ``distinct_on_conflict``: see
        ``GraphWriter.write``; the result names the identity published.
        ``on_prepared``: see ``GraphWriter.write``. ``replace``: a complete
        snapshot of the repository nothing else needs, with its record keys
        (see ``GraphWriter.replace``): it is changed into the new one in
        place, so only the records that changed are written. When that
        cannot be done (too much changed, the new snapshot is stored
        already) the graph is written in full; the previous snapshot may be
        gone either way. ``release``: the caller hands ``outputs`` (a list)
        over: it is emptied once they are combined, so the write reuses
        their memory.
        """
        given, outputs = outputs, list(outputs)
        revision = snapshot_id
        name = "+".join(output.metadata.tool_name for output in outputs)
        warnings = [w for output in outputs for w in output.metadata.warnings]
        metadata = [output.metadata.to_dict() for output in outputs]
        if release:
            given.clear()
        try:
            merged, revision = _combine(
                outputs,
                repo_url,
                snapshot_id,
                self.config,
                failed_tools,
                release=release,
            )
            outputs.clear()
            stats = None
            if replace is not None and replace["snapshot_id"] != revision:
                stats = await self.graph_writer.replace(
                    merged,
                    replace,
                    repo_url=repo_url,
                    snapshot_id=revision,
                    on_prepared=on_prepared,
                )
                if stats.errors:
                    logger.info(
                        "Writing the graph in full, not in place: %s",
                        "; ".join(stats.errors),
                    )
                    stats = None
            if stats is None:
                stats = await self.graph_writer.write(
                    merged,
                    repo_url=repo_url,
                    snapshot_id=revision,
                    distinct_on_conflict=distinct_on_conflict,
                    on_prepared=on_prepared,
                )
            revision = stats.snapshot_id or revision
        except (ValueError, TypeError, KeyError) as exc:
            stats = WriteStats(errors=[str(exc)], snapshot_id=revision)
        result = WriteResult(
            name,
            not stats.errors,
            stats,
            list(stats.errors),
            warnings,
            revision,
            metadata,
        )
        self._write_history.append(result)
        return result

    async def link_commit(self, repo_url, snapshot_id, commit):
        """Record that a complete snapshot was analyzed from ``commit``.

        The link is an observation kept beside the snapshot, outside its content
        fingerprint: the same content analyzed at several commits is one snapshot
        linked to each. Callers decide eligibility (see deepthought.core.revisions).
        """
        from deepthought.core.revisions import is_commit

        if not is_commit(commit):
            raise ValueError("commit must be a full lowercase hex Git object name")
        async with self.neo4j_driver.session(
            database=self.graph_writer.database
        ) as session:
            result = await session.run(
                "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,status:'complete'}) "
                "SET s.source_commits = CASE WHEN $commit IN coalesce(s.source_commits,[]) "
                "THEN s.source_commits ELSE coalesce(s.source_commits,[]) + $commit END "
                "RETURN s.source_commits AS commits",
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                commit=commit,
            )
            record = await result.single()
        if record is None:
            raise ValueError("Selected repository snapshot is missing or incomplete")
        return sorted(record["commits"])

    def get_total_stats(self):
        return {
            "nodes_created": sum(
                r.stats.nodes_created for r in self._write_history if r.success
            ),
            "relationships_created": sum(
                r.stats.relationships_created for r in self._write_history if r.success
            ),
            "successful_imports": sum(r.success for r in self._write_history),
            "failed_imports": sum(not r.success for r in self._write_history),
        }
