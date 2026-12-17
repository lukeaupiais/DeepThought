"""Verified Neo4j handoff and query evidence; no agent/provider launcher.

The actual registered AnalysisTool, shared writer and production query service
remain the only extraction/storage/query implementations. Receipts bind observed
reads to the prepared graph; they are not signed remote attestations.
"""

import asyncio
from copy import deepcopy
import json
import logging
import math
import os
import re
from pathlib import Path
from threading import Lock
import time
from types import SimpleNamespace
from uuid import uuid4

from . import _digest, _shared_dict, _verify_source, prepare

logger = logging.getLogger(__name__)


INTERFACE = "deepthought.query.service.GraphQueryService"


def _prepare_tools(scenario, workspace, registry, access, additional_tools):
    """``prepare`` the scenario's tool and each additional tool for the same
    scenario: (the tool's preparation, [each additional one's], [each tool's
    StandardizedOutput, the scenario's tool first]), as running them one
    after another gives.

    Every contributing tool resolves names through the same SCIP indexes,
    ingested once. The additional tools read the workspace and those
    indexes, and reuse the source analysis the scenario's tool keeps in
    memory (engine.AFTER_ANALYSIS), never its facts: once that analysis is
    in, each runs in a process of its own beside the rest of the scenario's
    tool (as many as ``$DEEPTHOUGHT_TOOL_PROCESSES`` and the memory available
    allow; the rest run here afterwards, as does one stopped by a signal)."""
    from . import load_scenario, validate_scenario

    scenario = (
        load_scenario(scenario)
        if isinstance(scenario, (str, Path))
        else validate_scenario(scenario)
    )
    if (
        len(set(additional_tools)) != len(additional_tools)
        or scenario["tool"] in additional_tools
    ):
        raise ValueError("Each evaluation tool may contribute once")
    # One check of the source before the first tool and one after the last
    # cover every tool in between.
    before = _verify_source(scenario, workspace)
    scip, kept, forked = {}, [], {}

    def supplemental(name, into):
        supplemental_scenario = deepcopy(scenario)
        supplemental_scenario["tool"] = name
        return prepare(
            supplemental_scenario,
            workspace,
            registry=registry,
            tool_access=access,
            scip=scip,
            outputs=into,
            digest_output=False,
            verified=before,
        )

    def in_child(name):
        """Start ``supplemental(name)`` in a forked child of its own."""
        from ..common.tool_processes import fork_analysis

        async def run():
            from ..analysis.engine import code_trace

            code_trace.forked()
            own = []
            extra = await asyncio.to_thread(supplemental, name, own)
            return extra, own[0]

        return fork_analysis(run)

    def start_others():
        import gc

        from ..common.tool_processes import affordable_children, tool_processes

        later = list(additional_tools[: max(0, tool_processes() - 1)])
        for name in later[: affordable_children(len(later))]:
            forked[name] = in_child(name)
        if forked:
            gc.unfreeze()

    def alone(name):
        """(preparation, output) of a tool the others did not start, made
        in a child of its own when outputs are kept: the code a tool runs
        here would count for every tool after it (the process's history,
        ``code_trace``), so a change to one tool's code would run every later
        one again. None when the child was stopped by a signal."""
        import gc

        from . import REUSE_VARIABLE

        if os.environ.get(REUSE_VARIABLE, "1") == "0":
            return None
        child = in_child(name)
        gc.unfreeze()
        try:
            return child.result()
        finally:
            child.stop()

    from ..analysis.adapters.languages.typescript import modules as ts_modules

    # The tools ask the TypeScript compiler the same question of one tree:
    # the forked ones take the first tool's answer.
    with ts_modules.sharing():
        try:
            prepared = prepare(
                scenario,
                workspace,
                registry=registry,
                tool_access=access,
                scip=scip,
                # The tools' own outputs are written; private_tool_output holds
                # the same records (rebuilding outputs from it took as long as
                # the write).
                outputs=kept,
                # Combined outputs are digested once, as a whole.
                digest_output=not additional_tools,
                on_analysed=start_others if additional_tools else None,
                verified=before,
            )
            extras = []
            # The scenario's tool's records wait on disk while the others
            # run: the largest output of all, needed again only to combine.
            spilled = _spill(kept, prepared) if additional_tools and kept else None
            # So do each additional tool's preparation and output while the
            # later ones run, so their memory does not stack on it (the last
            # one is needed at once).
            held = []
            for name in additional_tools:
                if name in forked:
                    found = forked[name].result()
                else:
                    found = alone(name)
                if found is None:
                    # Not forked, or stopped by a signal (most likely the
                    # kernel, for memory): run here, alone.
                    own = []
                    found = supplemental(name, own), own[0]
                held.append(_Spilled(found) if name != additional_tools[-1] else found)
                del found
            for item in held:
                extra, output = item.load() if isinstance(item, _Spilled) else item
                extras.append(extra)
                kept.append(output)
            del held
            if spilled is not None:
                kept[0], prepared["private_tool_output"] = spilled.load()
            if _verify_source(scenario, workspace) != before:
                raise ValueError("Source changed during tool preparation")
        finally:
            for child in forked.values():
                child.stop()
    return prepared, extras, kept


class _Spilled:
    def __init__(self, output):
        import pickle
        import tempfile

        from ..common.cache import cache_directory

        # On disk, never the temporary directory: that may be held in memory.
        parent = cache_directory() / "spilled-outputs"
        parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=parent, suffix=".pickle")
        self.path = Path(name)
        with open(handle, "wb") as stream:
            pickle.dump(output, stream, protocol=pickle.HIGHEST_PROTOCOL)

    def load(self):
        import pickle

        try:
            with open(self.path, "rb") as stream:
                return pickle.load(stream)
        finally:
            self.path.unlink(missing_ok=True)


def _spill(kept, prepared):
    """Write the first tool's output, and the records ``prepared`` shares
    with it, to disk and let go of them; the returned handle loads both
    (sharing their records again)."""
    spilled = _Spilled((kept[0], prepared["private_tool_output"]))
    kept[0] = prepared["private_tool_output"] = None
    return spilled


def prepare_neo4j(
    scenario,
    workspace,
    *,
    tool_access=None,
    settings=None,
    registry=None,
    additional_tools=(),
    verification_timeout=30,
):
    """Extract once, import through the shared coordinator and verify DB readback.

    settings contains explicit connection configuration or comes from the normal
    DEEPTHOUGHT_NEO4J_* environment. Credentials never enter the handoff/receipt.
    Caller supplies the actual agent transport and isolates the private oracle.

    A database holding another graph of the same snapshot (from other engine
    code) is emptied and written afresh. With ``$DEEPTHOUGHT_NEO4J_TRUST_VERIFIED``
    set to 1, a database already holding exactly this graph, written and read
    back in full by an earlier preparation, is not read back again: nothing
    detects a change made to it in between, so it is off by default.

    A database holding another snapshot of the same repository, stored and
    verified by an earlier preparation that kept its record keys (beside the
    kept tool outputs), is changed into this snapshot in place: only the
    records that differ are deleted and written (``GraphWriter.replace``), and
    the result is read back in full as after a full write. With the setting
    above, only the records written are read back, with the counts. If the
    change fails, the database is emptied and the graph written in full.
    """
    from ..apps.graph_cli import connection_settings

    if (
        type(verification_timeout) not in (int, float)
        or not math.isfinite(verification_timeout)
        or not 0 < verification_timeout <= 300
    ):
        raise ValueError(
            "Verification timeout must be finite, positive and at most 300 seconds"
        )
    settings = dict(connection_settings() if settings is None else settings)
    if settings.get("database", "neo4j") == "system":
        raise ValueError("The system database is not an evaluation graph")
    access = (
        tool_access
        if tool_access is not None
        else {
            "command": "deepthought-mcp",
            "help": "Use the configured DeepThought MCP tools searchCodeElements, "
            "getCodeContext and getFileStructure with the supplied repository_id and "
            "snapshot_id. queryGraph is optional for a dedicated snapshot database.",
        }
    )
    if not isinstance(additional_tools, (list, tuple)) or any(
        not isinstance(name, str) or not name for name in additional_tools
    ):
        raise ValueError("Additional evaluation tools require a sequence of names")
    prepared, extras, outputs = _prepare_tools(
        scenario, workspace, registry, access, additional_tools
    )
    output = outputs[0]
    if additional_tools:
        from ..analysis.engine.write_coordinator import _combine, WriteCoordinatorConfig

        for extra in extras:
            if extra["provenance"]["source"] != prepared["provenance"]["source"]:
                raise ValueError(
                    "Evaluation tool contributions have different source inputs"
                )
            prepared["preparation"]["wall_seconds"] += extra["preparation"][
                "wall_seconds"
            ]
        revision = _digest(
            [item.metadata.custom_metrics["snapshot_id"] for item in outputs]
        )
        output, _ = _combine(
            outputs,
            prepared["scenario"]["source"].get(
                "repository", "synthetic://" + prepared["scenario"]["id"]
            ),
            revision,
            WriteCoordinatorConfig(),
        )
        # Combined into copies: the tools' own records are let go of before
        # the write prepares its own.
        contributing = [
            {
                "name": item.metadata.tool_name,
                "version": item.metadata.tool_version,
                "source_snapshot_id": item.metadata.custom_metrics["snapshot_id"],
            }
            for item in outputs
        ]
        outputs.clear()
        for extra in extras:
            extra["private_tool_output"] = None
        prepared["private_tool_output"] = _shared_dict(output)
        prepared["provenance"].update(
            tool_output_sha256=_digest(prepared["private_tool_output"]),
            tool_status=output.metadata.custom_metrics["analysis_status"],
            contributing_tools=contributing,
        )
        prepared["preparation"]["model_tokens"] = output.metadata.custom_metrics[
            "model_tokens"
        ]
    repo = prepared["scenario"]["source"].get(
        "repository", "synthetic://" + prepared["scenario"]["id"]
    )
    snapshot = output.metadata.custom_metrics.get("snapshot_id")

    async def store_and_verify():
        from ..analysis.engine.write_coordinator import WriteCoordinator
        from ..storage.graph import Neo4jConnectionManager, setup_schema

        from ..storage.graph.writer import record_keys

        from .readback import ranges, read_digests

        started = time.monotonic()
        expected = {}

        def keep_digests(payload, fingerprint):
            # Only the digests are kept for the readback check, not a second
            # copy of the graph beside the one the writer prepares.
            expected["fingerprint"] = fingerprint
            if _keep_records():
                expected["keys"] = record_keys(payload)
                if previous is not None:
                    expected["changed"] = _changed_digests(
                        payload, expected["keys"], previous
                    )
            expected["counts"] = (len(payload["nodes"]), len(payload["relationships"]))
            if "changed" in expected and _trust_verified() and previous["verified"]:
                # Only the records written are read back (see below): the
                # digests of the rest are not needed.
                return
            # The prepared nodes are sorted by qualified_name.
            expected["ranges"] = ranges(
                [row["properties"]["qualified_name"] for row in payload["nodes"]],
                len(payload["nodes"]) + len(payload["relationships"]),
            )
            expected["nodes"] = sorted(_digest(row) for row in payload["nodes"])
            expected["edges"] = sorted(
                _digest(
                    {
                        "source": row["source"],
                        "target": row["target"],
                        "type": row["type"],
                        "properties": {
                            **row["properties"],
                            "_dt_edge_id": row["edge_id"],
                        },
                    }
                )
                for row in payload["relationships"]
            )

        manager = Neo4jConnectionManager(**settings)
        database = manager.database
        scope = {"repo_url": repo, "snapshot_id": snapshot}
        previous = None
        async with manager:
            async with manager.driver.session(database=database) as session:
                rows = await session.run(
                    "MATCH (n) WHERE n.repo_url IS NULL OR n.snapshot_id IS NULL "
                    "OR n.repo_url<>$repo_url OR n.snapshot_id<>$snapshot_id "
                    "RETURN n.repo_url AS repo_url,n.snapshot_id AS snapshot_id,"
                    "count(n) AS nodes",
                    repo_url=repo,
                    snapshot_id=snapshot,
                )
                others = [dict(row) async for row in rows]
                if others:
                    # Another snapshot of this repository alone, whose
                    # records an earlier preparation kept: it is changed into
                    # this one in place (only changed records are written).
                    previous = await _previous_snapshot(session, repo, snapshot, others)
                    if previous is None:
                        if not await _abandoned(session, repo, others):
                            raise ValueError(
                                "Neo4j evaluations require a dedicated "
                                "repository/snapshot database"
                            )
                        # What an interrupted write of this repository left:
                        # no snapshot of it is complete.
                        await _empty(manager.driver, database)
                held = await _stored_marker(session, scope)
            await setup_schema(manager.driver, database=database)
            coordinator = WriteCoordinator(manager.driver, database=database)

            def compare_held(payload, fingerprint):
                keep_digests(payload, fingerprint)
                if held is not None and held["hash"] != fingerprint:
                    # An earlier graph of this snapshot (made by other code):
                    # nothing is written over it (see below).
                    expected["held_elsewhere"] = True
                    raise _HeldElsewhere

            # Several tools' outputs were combined above into ``output``
            # (under the revision ``snapshot``); it is written as it is, not
            # combined a second time.
            if previous is not None:
                stats = await coordinator.graph_writer.replace(
                    output,
                    previous,
                    repo_url=repo,
                    snapshot_id=snapshot,
                    on_prepared=keep_digests,
                )
                result = SimpleNamespace(
                    success=not stats.errors, errors=stats.errors, stats=stats
                )
                if not result.success:
                    # Neither snapshot is left (see GraphWriter.replace):
                    # the graph is written in full instead.
                    logger.warning(
                        "Not changing the stored snapshot in place (%s); "
                        "writing it in full",
                        "; ".join(stats.errors),
                    )
                    await _empty(manager.driver, database)
                    previous = None
                    expected.clear()
                    result = await coordinator.write_tool_output(
                        output.metadata.tool_name,
                        output,
                        repo,
                        on_prepared=keep_digests,
                    )
            else:
                result = await coordinator.write_tool_output(
                    output.metadata.tool_name, output, repo, on_prepared=compare_held
                )
            if not result.success and expected.get("held_elsewhere"):
                # The database is this snapshot's alone (checked above), and
                # it holds another graph of it: it is emptied and the graph
                # written afresh, so an offline bulk import can load it.
                await _empty(manager.driver, database)
                held = None
                result = await coordinator.write_tool_output(
                    output.metadata.tool_name, output, repo, on_prepared=keep_digests
                )
            if not result.success:
                raise ValueError(
                    "Neo4j evaluation import failed: " + "; ".join(result.errors)
                )
            async with manager.driver.session(database=database) as session:
                marker = await _stored_marker(session, scope)
            fingerprint = expected["fingerprint"]
            if marker is None or marker["hash"] != fingerprint:
                raise ValueError("Neo4j publication does not match extracted facts")
            counts = expected["counts"]
            if (
                _trust_verified()
                and result.stats.reused
                and marker["verified"] == fingerprint
                and (marker["nodes"], marker["relationships"]) == counts
            ):
                # Stored and read back in full by an earlier preparation, and
                # complete snapshots are never written again: the same graph,
                # unless something else changed the database since.
                pass
            elif (
                _trust_verified()
                and previous is not None
                and previous["verified"]
                and "changed" in expected
                and (marker["nodes"], marker["relationships"]) == counts
            ):
                # Changed from a snapshot read back in full before: only the
                # records written now are read back (with the counts checked
                # above), on the same assumption as the case above.
                await _verify_changed(
                    manager.driver, database, scope, expected["changed"]
                )
                await _mark_verified(manager.driver, database, scope, fingerprint)
            elif "nodes" not in expected:
                raise ValueError("Neo4j publication does not match extracted facts")
            else:
                # Every stored record is read back and digested, in worker
                # processes that each read one range of the nodes.
                actual_nodes, actual_edges = await asyncio.to_thread(
                    read_digests,
                    {**settings, "database": database},
                    repo,
                    snapshot,
                    expected["ranges"],
                    verification_timeout,
                )
                if actual_nodes != expected["nodes"]:
                    raise ValueError("Neo4j node readback differs from extracted facts")
                if actual_edges != expected["edges"]:
                    raise ValueError(
                        "Neo4j relationship readback differs from extracted facts"
                    )
                await _mark_verified(manager.driver, database, scope, fingerprint)
            if "keys" in expected:
                _keep_stored_records(repo, snapshot, fingerprint, expected["keys"])
        return {
            "backend": "neo4j",
            "interface": INTERFACE,
            "database": database,
            "repo_url": repo,
            "snapshot_id": snapshot,
            "content_hash": fingerprint,
            "nodes": counts[0],
            "relationships": counts[1],
            "verified": True,
            "wall_seconds": time.monotonic() - started,
        }

    receipt = asyncio.run(store_and_verify())
    prepared["neo4j"] = receipt
    access = prepared["contexts"]["treatment"]["tool_access"]
    access.update(
        {
            "backend": "neo4j",
            "interface": INTERFACE,
            "database": receipt["database"],
            "repository_id": repo,
            "snapshot_id": snapshot,
            "available_capabilities": output.metadata.custom_metrics.get(
                "capabilities", []
            ),
        }
    )
    provenance = prepared["provenance"]
    provenance["evaluation_interface"] = "neo4j"
    provenance["neo4j_sha256"] = _digest(receipt)
    provenance["tool_access_sha256"] = _digest(access)
    provenance["actor_context_sha256"]["treatment"] = _digest(
        prepared["contexts"]["treatment"]
    )
    prepared["input_id"] = _digest(provenance)
    prepared["preparation"]["neo4j_wall_seconds"] = receipt["wall_seconds"]
    return prepared


TRUST_VERIFIED_VARIABLE = "DEEPTHOUGHT_NEO4J_TRUST_VERIFIED"


def _trust_verified():
    import os

    return os.environ.get(TRUST_VERIFIED_VARIABLE) == "1"


class _HeldElsewhere(Exception):
    """The database holds another graph of the snapshot being written."""


async def _stored_marker(session, scope):
    """The snapshot's complete publication marker: its content hash, the
    hash an evaluation read back and verified, and its counts; None when
    the snapshot is not complete in the database."""
    rows = await session.run(
        "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,"
        "status:'complete'}) RETURN s.content_hash AS hash, "
        "s.verified_content_hash AS verified, s.node_count AS nodes, "
        "s.relationship_count AS relationships",
        scope,
    )
    found = await rows.single()
    return None if found is None else dict(found)


async def _empty(driver, database):
    """Delete everything in the database in bounded transactions,
    relationships first, so no transaction detaches a hub node."""
    async with driver.session(database=database) as session:
        for query in (
            "MATCH ()-[r]->() CALL { WITH r DELETE r } IN TRANSACTIONS OF 10000 ROWS",
            "MATCH (n) CALL { WITH n DELETE n } IN TRANSACTIONS OF 10000 ROWS",
        ):
            await (await session.run(query)).consume()


class QueryRecorder:
    """Observer for the real GraphQueryService, configured outside actor control.

    Use a fresh run_id and an evaluator-owned output path per session. Store this
    file outside the actor namespace. JSON hashes detect changes, not forgery by
    a privileged caller; independent native/server-log review remains necessary.
    """

    def __init__(self, input_id, run_id, path=None):
        if not all(isinstance(v, str) and v.strip() for v in (input_id, run_id)):
            raise ValueError("Query evidence needs preparation and run identities")
        self.input_id, self.run_id = input_id, run_id
        self.path = Path(path) if path is not None else None
        self.events = []
        self.lock = Lock()
        if self.path is not None:
            # Refuse reuse: receipts from a previous actor cannot silently accumulate.
            with self.path.open("x"):
                pass

    def __call__(self, event):
        event = deepcopy(event)
        event.update(
            input_id=self.input_id,
            run_id=self.run_id,
            schema_version=1,
            call_id=uuid4().hex,
        )
        event["event_id"] = _digest(event)
        with self.lock:
            if self.path is not None:
                with self.path.open("a") as stream:
                    stream.write(
                        json.dumps(event, sort_keys=True, allow_nan=False) + "\n"
                    )
            self.events.append(event)


def query_recorder_from_environment():
    """Opt-in instrumentation shared by the existing CLI and MCP adapters."""
    import os

    keys = (
        "DEEPTHOUGHT_EVAL_INPUT_ID",
        "DEEPTHOUGHT_EVAL_RUN_ID",
        "DEEPTHOUGHT_EVAL_QUERY_LOG",
    )
    values = [os.environ.get(key) for key in keys]
    if not any(values):
        return None
    if not all(values):
        raise ValueError("Set all three DEEPTHOUGHT_EVAL_* query audit settings")
    # Separate CLI processes may serve one actor. The parent owns/creates the log;
    # an observer instance never imports any engine facts or grading labels.
    recorder = QueryRecorder(values[0], values[1])
    recorder.path = Path(values[2])
    if not recorder.path.is_file() or recorder.path.is_symlink():
        raise ValueError("Evaluator must create a regular query log before agent use")
    return recorder


def assess_graph_evidence(record):
    """Recompute interface eligibility; never trust a caller's acceptance flag."""
    profile = record["provenance"].get("evaluation_interface")
    if profile != "neo4j":
        return {
            "status": "unverified_graph_interface"
            if record["provenance"].get("delivery_mode") == "tool_access"
            else "raw_context_control",
            "successful_calls": 0,
        }
    graph = record.get("neo4j")
    if not isinstance(graph, dict) or _digest(graph) != record["provenance"].get(
        "neo4j_sha256"
    ):
        raise ValueError("Neo4j readback identity mismatch")
    if (
        graph.get("verified") is not True
        or graph.get("backend") != "neo4j"
        or graph.get("interface") != INTERFACE
    ):
        raise ValueError("A verified Neo4j graph preparation is required")
    run_id = record.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        return {"status": "unverified_graph_run", "successful_calls": 0}
    events = record.get("graph_queries")
    if events is None or events == []:
        return {"status": "graph_not_used_or_unverified", "successful_calls": 0}
    if not isinstance(events, list):
        raise ValueError("Graph query evidence must be a list or unknown")
    seen = set()
    for original in events:
        if not isinstance(original, dict):
            raise ValueError("Invalid graph query receipt")
        event = deepcopy(original)
        claimed = event.pop("event_id", None)
        if claimed != _digest(event):
            raise ValueError("Graph query receipt identity mismatch")
        if claimed in seen:
            return {"status": "replayed_graph_evidence", "successful_calls": 0}
        seen.add(claimed)
        if event.get("input_id") != record["input_id"] or event.get("run_id") != run_id:
            return {"status": "wrong_graph_run", "successful_calls": 0}
        if any(
            event.get(k) != graph.get(k)
            for k in (
                "backend",
                "interface",
                "database",
                "repo_url",
                "snapshot_id",
                "content_hash",
            )
        ):
            return {"status": "wrong_graph", "successful_calls": 0}
        if (
            type(event.get("schema_version")) is not int
            or event["schema_version"] != 1
            or event.get("status") != "succeeded"
        ):
            return {"status": "graph_query_failed", "successful_calls": 0}
        for key in ("response_bytes", "returned"):
            if type(event.get(key)) is not int or event[key] < 0:
                raise ValueError("Graph query counts must be nonnegative integers")
        if type(event.get("truncated")) is not bool or event["response_bytes"] == 0:
            raise ValueError(
                "Graph response evidence needs nonzero bytes and a boolean truncation flag"
            )
        for key in ("query_sha256", "response_sha256", "call_id"):
            if not isinstance(event.get(key), str) or not re.fullmatch(
                r"[a-f0-9]{32,64}", event[key]
            ):
                raise ValueError(
                    "Graph query evidence needs valid query/response/call identities"
                )
        wall = event.get("wall_seconds")
        if type(wall) not in (int, float) or not math.isfinite(wall) or wall < 0:
            raise ValueError("Graph query time must be finite and nonnegative")
    return {
        "status": "verified_neo4j_access",
        "successful_calls": len(events),
        "response_bytes": sum(e["response_bytes"] for e in events),
        "query_wall_seconds": sum(e["wall_seconds"] for e in events),
        "receipt_provenance": "observed_server_events_not_signed_attestations",
    }


def _keep_records():
    import os

    from . import REUSE_VARIABLE

    return os.environ.get(REUSE_VARIABLE, "1") != "0"


def _stored_records_path(content_hash):
    """Where the record keys of the stored graph with ``content_hash`` are
    kept: beside the kept tool outputs, within their byte budget."""
    from hashlib import sha256

    from . import _kept_path

    key = sha256(f"stored-records\n{content_hash}".encode()).hexdigest()
    return _kept_path(key) / "output.pickle"


def _keep_stored_records(repo, snapshot, content_hash, keys):
    """Keep the ``record_keys`` of a graph stored and verified in full, so a
    later preparation can change it into its successor in place."""
    import os
    import pickle
    from array import array

    from . import _prune_kept

    path = _stored_records_path(content_hash)
    if path.exists():
        try:
            os.utime(path)
        except OSError:
            pass
        return
    nodes, edges = keys
    names = list(nodes)
    index = {name: number for number, name in enumerate(names)}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(f".output.{os.getpid()}")
        with open(staged, "wb") as stream:
            pickle.dump(
                {
                    "repo_url": repo,
                    "snapshot_id": snapshot,
                    "content_hash": content_hash,
                    "names": names,
                    "node_keys": b"".join(nodes[name] for name in names),
                    "edge_ids": bytes.fromhex("".join(edges)),
                    "edge_sources": array("I", (index[s] for s in edges.values())),
                },
                stream,
                protocol=pickle.HIGHEST_PROTOCOL,
            )
        os.replace(staged, path)
    except (OSError, KeyError, ValueError):
        return
    _prune_kept(path.parent.parent.parent)


def _stored_records(repo, snapshot, content_hash):
    """The ``record_keys`` kept for the stored graph with ``content_hash``
    (of ``repo`` at ``snapshot``), or None."""
    import os
    import pickle

    path = _stored_records_path(content_hash)
    try:
        with open(path, "rb") as stream:
            kept = pickle.load(stream)
        os.utime(path)
    except (OSError, ValueError, EOFError, pickle.UnpicklingError):
        return None
    if (kept["repo_url"], kept["snapshot_id"], kept["content_hash"]) != (
        repo,
        snapshot,
        content_hash,
    ):
        return None
    names, keys = kept["names"], kept["node_keys"]
    nodes = {name: keys[16 * n : 16 * n + 16] for n, name in enumerate(names)}
    ids = kept["edge_ids"].hex()
    edges = {
        ids[64 * n : 64 * n + 64]: names[source]
        for n, source in enumerate(kept["edge_sources"])
    }
    return nodes, edges


async def _previous_snapshot(session, repo, snapshot, others):
    """The other snapshot the database holds, as ``GraphWriter.replace``
    takes it (with ``verified``: read back in full when it was stored),
    when it is one complete snapshot of ``repo`` whose record keys were
    kept and nothing of ``snapshot`` is stored yet; else None."""
    if len(others) != 1 or others[0]["repo_url"] != repo:
        return None
    old = others[0]["snapshot_id"]
    if not old or old == snapshot or not _keep_records():
        return None
    rows = await session.run(
        "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
        "RETURN count(n) AS nodes",
        repo_url=repo,
        snapshot_id=snapshot,
    )
    if (await rows.single(strict=True))["nodes"]:
        return None
    marker = await _stored_marker(session, {"repo_url": repo, "snapshot_id": old})
    if marker is None:
        return None
    kept = _stored_records(repo, old, marker["hash"])
    if kept is None:
        return None
    nodes, edges = kept
    if (marker["nodes"], marker["relationships"]) != (len(nodes), len(edges)):
        return None
    return {
        "snapshot_id": old,
        "content_hash": marker["hash"],
        "nodes": nodes,
        "edges": edges,
        "verified": marker["verified"] == marker["hash"],
    }


async def _abandoned(session, repo, others):
    """Whether every other record is ``repo``'s and none of its snapshots is
    complete: what an interrupted write of the repository left behind."""
    if any(row["repo_url"] != repo or not row["snapshot_id"] for row in others):
        return False
    rows = await session.run(
        "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,status:'complete'}) "
        "WHERE s.snapshot_id IN $snapshots RETURN count(s) AS complete",
        repo_url=repo,
        snapshots=[row["snapshot_id"] for row in others],
    )
    return not (await rows.single(strict=True))["complete"]


def _changed_digests(payload, keys, previous):
    """The readback digests of the records ``GraphWriter.replace`` writes
    for ``payload``: ``{"nodes": {name: digest}, "edges": {source: sorted
    digests of every relationship leaving it}}`` for the nodes it writes and
    the sources of the relationships it writes."""
    nodes, _ = keys
    old_nodes, old_edges = previous["nodes"], previous["edges"]
    gone = {name for name, key in old_nodes.items() if nodes.get(name) != key}
    written = {
        row["properties"]["qualified_name"]: _digest(row)
        for row in payload["nodes"]
        if row["properties"]["qualified_name"] in gone
        or row["properties"]["qualified_name"] not in old_nodes
    }
    sources = {
        rel["source"]
        for rel in payload["relationships"]
        if rel["edge_id"] not in old_edges
        or rel["source"] in gone
        or rel["target"] in gone
    }
    # A relationship deleted without a replacement leaves its source with
    # one fewer: that source is read back too.
    sources.update(
        source
        for edge_id, source in old_edges.items()
        if edge_id not in keys[1] and source in nodes
    )
    edges = {source: [] for source in sources}
    for rel in payload["relationships"]:
        if rel["source"] in edges:
            edges[rel["source"]].append(
                _digest(
                    {
                        "source": rel["source"],
                        "target": rel["target"],
                        "type": rel["type"],
                        "properties": {
                            **rel["properties"],
                            "_dt_edge_id": rel["edge_id"],
                        },
                    }
                )
            )
    return {
        "nodes": written,
        "edges": {source: sorted(found) for source, found in edges.items()},
    }


async def _verify_changed(driver, database, scope, changed):
    """Read back the records ``_changed_digests`` names and compare them."""
    names, sources = sorted(changed["nodes"]), sorted(changed["edges"])
    nodes, edges = {}, {}
    async with driver.session(database=database) as session:
        for start in range(0, len(names), 10_000):
            rows = await session.run(
                "UNWIND $names AS name MATCH (n:GraphNode {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,qualified_name:name}) "
                "RETURN name, labels(n) AS labels, properties(n) AS properties",
                scope,
                names=names[start : start + 10_000],
            )
            async for row in rows:
                nodes[row["name"]] = _digest(
                    {"labels": sorted(row["labels"]), "properties": row["properties"]}
                )
        for start in range(0, len(sources), 10_000):
            rows = await session.run(
                "UNWIND $names AS name MATCH (a:GraphNode {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,qualified_name:name})-[r]->(b) "
                "RETURN a.qualified_name AS source,b.qualified_name AS target,"
                "type(r) AS type,properties(r) AS properties,"
                "b.repo_url AS target_repo,b.snapshot_id AS target_snapshot",
                scope,
                names=sources[start : start + 10_000],
            )
            async for record in rows:
                row = dict(record)
                if (row.pop("target_repo"), row.pop("target_snapshot")) != (
                    scope["repo_url"],
                    scope["snapshot_id"],
                ):
                    raise ValueError("Neo4j relationship escapes the prepared graph")
                edges.setdefault(row["source"], []).append(_digest(row))
    if nodes != changed["nodes"]:
        raise ValueError("Neo4j node readback differs from extracted facts")
    found = {source: sorted(edges.get(source, [])) for source in changed["edges"]}
    if found != changed["edges"]:
        raise ValueError("Neo4j relationship readback differs from extracted facts")


async def _mark_verified(driver, database, scope, fingerprint):
    async with driver.session(database=database) as session:
        await session.run(
            "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id,status:'complete'}) "
            "WHERE s.content_hash=$hash SET s.verified_content_hash=$hash",
            scope,
            hash=fingerprint,
        )
