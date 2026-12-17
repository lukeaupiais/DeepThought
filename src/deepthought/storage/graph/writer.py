"""Port of the original GraphWriter batch persistence and standardized records.

Retained: tool-agnostic node/relationship batches, parameterized UNWIND writes,
label grouping, endpoint identity checks and WriteStats. Adapted: snapshot-scoped
identity replaces global internal-ID caches. Cross-analysis property guessing,
APOC merge policies and create-only duplication are deliberately not reproduced.

Publication is staged, so a large repository never needs one transaction the
size of its graph (Neo4j's dbms.memory.transaction.total.max refuses that).
The writer claims the snapshot marker (status ``writing``, owned by one writer
token), writes nodes and relationships in bounded transactions that each check
the claim, then turns the marker ``complete`` only after the stored counts
match. Readers accept complete markers only. A failed write removes what it
wrote; an abandoned one (its heartbeat older than the lease) is cleared by the
next writer of the same snapshot before it writes.
"""

import asyncio
import gc
import json
import logging
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from ...core.tools.evidence import validate_edge_evidence
from ...common.canonical_json import json_sha256
from .encoding import encode_properties

logger = logging.getLogger(__name__)


@dataclass
class WriteStats:
    nodes_created: int = 0
    nodes_updated: int = 0
    relationships_created: int = 0
    relationships_updated: int = 0
    errors: list[str] = field(default_factory=list)
    batch_count: int = 0
    total_time_seconds: float = 0.0
    snapshot_id: str | None = None
    reused: bool = False
    # Loaded offline into an empty database (see bulk_import).
    bulk_loaded: bool = False


@dataclass
class BatchConfig:
    node_batch_size: int = 5000
    relationship_batch_size: int = 10000
    transaction_timeout_seconds: float = 60
    # Each write transaction also stops at about this many property bytes, so
    # a batch of large records stays far below the server's transaction
    # memory limit (Neo4j's default is a fraction of its heap).
    batch_bytes: int = 16_000_000
    # A claim whose writer has not written for this long is abandoned.
    lease_seconds: float | None = None
    # How long a bulk import may take, including the server's restart and
    # its indexes' population afterwards.
    bulk_import_timeout_seconds: float = 3600

    def __post_init__(self):
        for value in (self.node_batch_size, self.relationship_batch_size):
            if type(value) is not int or not 1 <= value <= 100_000:
                raise ValueError("Batch sizes must be integers from 1 to 100000")
        if type(self.transaction_timeout_seconds) not in (int, float) or not (
            0 < self.transaction_timeout_seconds <= 3600
        ):
            raise ValueError("Transaction timeout must be positive and <=3600 seconds")
        if type(self.bulk_import_timeout_seconds) not in (int, float) or not (
            0 < self.bulk_import_timeout_seconds <= 86400
        ):
            raise ValueError("Bulk import timeout must be positive and <=86400 seconds")
        if type(self.batch_bytes) is not int or not 1 <= self.batch_bytes:
            raise ValueError("Batch bytes must be a positive integer")
        if self.lease_seconds is None:
            self.lease_seconds = 2 * self.transaction_timeout_seconds + 30
        if type(self.lease_seconds) not in (int, float) or not (
            self.transaction_timeout_seconds < self.lease_seconds <= 86400
        ):
            raise ValueError(
                "Lease must be longer than the transaction timeout and at most a day"
            )


# Labels and types already checked (a graph uses a few dozen, each many
# thousand times).
_IDENTIFIERS = set()


def identifier(value):
    if type(value) is str and value in _IDENTIFIERS:
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("Graph labels/types must be simple Cypher identifiers")
    _IDENTIFIERS.add(value)
    return value


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


@contextmanager
def _collector_paused():
    """Pause the cyclic garbage collector while millions of short records
    are made: they hold no cycles (reference counting frees them), but each
    collection walks every live object, the whole analysis included."""
    paused = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if paused:
            gc.enable()


def _paused(function, *args):
    with _collector_paused():
        return function(*args)


def _prepare(output, repo_url, snapshot_id, source_snapshot=None):
    """Validate the complete import before any writes; never guess missing edges.

    ``source_snapshot`` is the identity the output's nodes were made under
    when they are published under another (see ``GraphWriter.write``)."""
    if not isinstance(repo_url, str) or not repo_url.strip():
        raise ValueError("Repository identity is required")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise ValueError("Tool metadata must include a nonempty snapshot_id")
    nodes = {}
    for node in output.nodes:
        labels = sorted({identifier(label) for label in node.labels} | {"GraphNode"})
        if "AnalysisSnapshot" in labels:
            raise ValueError(
                "AnalysisSnapshot is reserved for storage publication markers"
            )
        props = dict(node.properties)
        if props.get("repo_url", repo_url) != repo_url:
            raise ValueError("Node repository differs from selected import")
        if props.get("snapshot_id", snapshot_id) not in (snapshot_id, source_snapshot):
            raise ValueError("Node snapshot differs from selected import")
        props.update(repo_url=repo_url, snapshot_id=snapshot_id)
        qname = props["qualified_name"]
        if qname in nodes:
            raise ValueError("Duplicate qualified_name within one snapshot")
        nodes[qname] = {"labels": labels, "properties": props}
    relationships = []
    seen = set()
    for rel in output.relationships:
        kind = identifier(rel.type)
        endpoints = []
        for match, labels in (
            (rel.source_match, rel.source_labels),
            (rel.target_match, rel.target_labels),
        ):
            qname = match["qualified_name"]
            if match.get("repo_url", repo_url) != repo_url or match.get(
                "snapshot_id", snapshot_id
            ) not in (snapshot_id, source_snapshot):
                raise ValueError(
                    "Relationship endpoints must remain inside selected snapshot"
                )
            if "snapshot_id" in match:
                match = {**match, "snapshot_id": snapshot_id}
            if qname not in nodes:
                if not rel.create_missing_nodes:
                    raise ValueError("Relationship endpoint is absent: " + qname)
                nodes[qname] = {
                    "labels": sorted({identifier(x) for x in labels} | {"GraphNode"}),
                    "properties": {
                        **match,
                        "repo_url": repo_url,
                        "snapshot_id": snapshot_id,
                    },
                }
            target = nodes[qname]
            if not set(labels) <= set(target["labels"]):
                raise ValueError(
                    "Relationship endpoint match does not match its node: %s "
                    "(%s, labels %s)" % (qname, kind, sorted(labels))
                )
            stored = target["properties"]
            for k, v in match.items():
                if stored.get(k) != v:
                    raise ValueError(
                        "Relationship endpoint match does not match its node: "
                        "%s (%s, %s)" % (qname, kind, k)
                    )
            endpoints.append(qname)
        props = dict(rel.properties)
        # Re-check at the storage boundary: records are mutable after construction.
        validate_edge_evidence(props)
        encoded = encode_properties(props)
        edge_id = sha256(_canonical([kind, endpoints, props]).encode()).hexdigest()
        if edge_id in seen:
            raise ValueError("Duplicate relationship within snapshot")
        seen.add(edge_id)
        relationships.append(
            {
                "type": kind,
                "source": endpoints[0],
                "target": endpoints[1],
                "properties": encoded,
                "edge_id": edge_id,
            }
        )
    metadata = output.metadata.to_dict()
    # Runtime measurements/timestamps do not alter the immutable semantic content.
    metadata.pop("timestamp", None)
    metadata.pop("execution_time_seconds", None)
    payload = {
        "nodes": sorted(
            nodes.values(), key=lambda x: x["properties"]["qualified_name"]
        ),
        "relationships": sorted(relationships, key=lambda x: x["edge_id"]),
        "metadata": metadata,
    }
    # Streamed: the same digest as hashing _canonical(payload), without it.
    fingerprint = json_sha256(payload, ensure_ascii=False, allow_nan=False)
    for node in payload["nodes"]:
        node["properties"] = encode_properties(node["properties"])
    return payload, fingerprint


class ClaimLost(RuntimeError):
    """Another writer took over this snapshot's publication."""


def _batches(rows, count, size_limit):
    """Consecutive slices of at most ``count`` rows and about ``size_limit``
    property bytes (a single larger row is a batch of its own)."""
    batch, size = [], 0
    for row in rows:
        weight = _weight(row["properties"])
        if batch and (len(batch) >= count or size + weight > size_limit):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += weight
    if batch:
        yield batch


def _weight(properties):
    total = 64
    for key, value in properties.items():
        total += len(key) + (
            len(value)
            if isinstance(value, str)
            else sum(len(x) if isinstance(x, str) else 8 for x in value)
            if isinstance(value, list)
            else 8
        )
    return total


_CLAIM = (
    "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "WHERE s.status='writing' AND s.writer=$token "
)


class SnapshotConflict(ValueError):
    """A complete snapshot holds different facts under the same identity."""


class GraphWriter:
    def __init__(self, driver, config=None, *, database="neo4j", bulk_import=None):
        """``bulk_import`` is the operator's offline import command (see
        ``bulk_import``); by default ``$DEEPTHOUGHT_NEO4J_BULK_IMPORT``, or,
        with that unset, the Neo4j container found serving this database for
        a large graph. ``False`` turns bulk loading off."""
        from .bulk_import import automatic, configured_command

        self.driver = driver
        self.config = config or BatchConfig()
        self.database = database
        self.bulk_import = (
            configured_command() if bulk_import is None else bulk_import or None
        )
        # Looked up once, at the first large write into an empty database.
        self._found = None if bulk_import is None and automatic() else False

    async def write(
        self,
        output,
        *,
        repo_url=None,
        snapshot_id=None,
        distinct_on_conflict=False,
        on_prepared=None,
    ):
        """Publish one snapshot completely or not at all; recorded errors always
        mean failure.

        A complete snapshot is immutable: publishing different facts under its
        identity fails. With ``distinct_on_conflict`` (an identity the caller
        derived from the source, not one it chose) the facts are published
        under an identity of their own instead, derived from the source's and
        the facts' fingerprint: the same source read by a changed analysis
        (a newer engine) is a new snapshot, published next to the old one.

        ``on_prepared(payload, fingerprint)`` sees each prepared payload before
        it is published (a caller that checks the stored graph against it
        then needs no second preparation).

        The caller should use WriteCoordinator for repository/tool admission.
        Schema must be installed first with setup_schema().
        """
        started = time.monotonic()
        snapshot_id = snapshot_id or output.metadata.custom_metrics.get("snapshot_id")
        stats = WriteStats(snapshot_id=snapshot_id)
        try:
            if (
                output.metadata.custom_metrics.get("analysis_status") != "succeeded"
                or output.metadata.errors
            ):
                raise ValueError("Only successful complete analysis may be published")
            if repo_url is None:
                repos = {n.properties.get("repo_url") for n in output.nodes}
                if len(repos) != 1:
                    raise ValueError("Select exactly one repository per import")
                repo_url = repos.pop()
            with _collector_paused():
                data, fingerprint = _prepare(output, repo_url, snapshot_id)
            command = self.bulk_import
            if command is None and self._found is not False:
                command = await self._found_command(data)
            if command is not None and await self._database_empty():
                bulk, seen = await self._bulk_or_empty(
                    output,
                    data,
                    fingerprint,
                    repo_url,
                    snapshot_id,
                    on_prepared,
                    command,
                )
                if bulk is not None:
                    bulk.total_time_seconds = time.monotonic() - started
                    return bulk
                if seen:
                    on_prepared = None
            if on_prepared is not None:
                _paused(on_prepared, data, fingerprint)
            async with self.driver.session(database=self.database) as session:
                try:
                    stats = await self._publish(
                        session, output, data, fingerprint, repo_url, snapshot_id
                    )
                except SnapshotConflict:
                    if not distinct_on_conflict:
                        raise
                    source, snapshot_id = (
                        snapshot_id,
                        sha256(f"{snapshot_id}\n{fingerprint}".encode()).hexdigest(),
                    )
                    # Prepared again under the new identity: the first
                    # preparation goes first, not beside it.
                    data = None
                    with _collector_paused():
                        data, fingerprint = _prepare(
                            output, repo_url, snapshot_id, source_snapshot=source
                        )
                    if on_prepared is not None:
                        _paused(on_prepared, data, fingerprint)
                    stats = await self._publish(
                        session, output, data, fingerprint, repo_url, snapshot_id
                    )
        except Exception as exc:  # noqa: BLE001 -- legacy WriteStats is the explicit failure result
            stats = WriteStats(snapshot_id=snapshot_id, errors=[str(exc)])
        stats.total_time_seconds = time.monotonic() - started
        return stats

    async def replace(
        self, output, previous, *, repo_url, snapshot_id=None, on_prepared=None
    ):
        """Publish ``output`` by changing the complete snapshot ``previous``
        names (see ``_replace``) instead of writing every record: after a
        small change to the code, only the records that changed are written.
        The stored graph is the same as ``write`` stores; the previous
        snapshot is gone afterwards. Failure leaves neither snapshot."""
        started = time.monotonic()
        snapshot_id = snapshot_id or output.metadata.custom_metrics.get("snapshot_id")
        try:
            if (
                output.metadata.custom_metrics.get("analysis_status") != "succeeded"
                or output.metadata.errors
            ):
                raise ValueError("Only successful complete analysis may be published")
            if snapshot_id == previous["snapshot_id"]:
                raise ValueError("A snapshot is not replaced by itself")
            with _collector_paused():
                data, fingerprint = _prepare(output, repo_url, snapshot_id)
            if on_prepared is not None:
                _paused(on_prepared, data, fingerprint)
            scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
            async with self.driver.session(database=self.database) as session:
                stats = await _replace(
                    self, session, output, data, fingerprint, scope, previous
                )
        except Exception as exc:  # noqa: BLE001 -- WriteStats is the explicit failure result
            stats = WriteStats(snapshot_id=snapshot_id, errors=[str(exc)])
        stats.total_time_seconds = time.monotonic() - started
        return stats

    async def drop(self, repo_url, snapshot_id):
        """Delete one complete snapshot: its marker stops being complete in
        the transaction that claims it, so no reader sees it half deleted,
        and its records go in bounded transactions. Returns whether a
        complete snapshot was found; a snapshot being written is left to its
        writer."""
        scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
        token = uuid4().hex

        async def take(tx):
            result = await tx.run(
                "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,"
                "snapshot_id:$snapshot_id,status:'complete'}) "
                "SET s.status='writing',s.writer=$token,s.heartbeat=timestamp() "
                "RETURN count(s) AS taken",
                **scope,
                token=token,
            )
            return (await result.single(strict=True))["taken"]

        async with self.driver.session(database=self.database) as session:
            if not await self._transaction(session, take):
                return False
            await self._clear(session, scope, token)

            async def release(tx):
                result = await tx.run(_CLAIM + "DELETE s", **scope, token=token)
                await result.consume()

            await self._transaction(session, release)
        return True

    async def _database_empty(self):
        """Bulk loading replaces the whole database, so it is used only for
        one that holds nothing at all (no other snapshot, no writer's
        claim)."""
        async with self.driver.session(database=self.database) as session:
            result = await session.run(
                "OPTIONAL MATCH (n) WITH n LIMIT 1 RETURN n IS NULL AS empty"
            )
            return (await result.single(strict=True))["empty"]

    async def _found_command(self, data):
        """The import command for the Neo4j container serving this database,
        when the graph is large enough to gain from it (see bulk_import)."""
        from .bulk_import import AUTO_RECORDS, docker_command, docker_container

        if len(data["nodes"]) + len(data["relationships"]) < AUTO_RECORDS:
            return None
        if self._found is None:
            self._found = False
            try:
                info = await self.driver.get_server_info()
                async with self.driver.session(database="system") as session:
                    result = await session.run(
                        "CALL dbms.components() YIELD edition RETURN edition"
                    )
                    editions = [record["edition"] async for record in result]
            except Exception:
                logger.debug("No server facts for a bulk import", exc_info=True)
                return None
            # Community servers hold one user database: a restart stops
            # nothing but the empty database being loaded.
            if editions != ["community"]:
                return None
            host, port = info.address[0], info.address[1]
            container = await asyncio.to_thread(docker_container, host, port)
            if container is not None:
                self._found = docker_command(container)
        return self._found or None

    async def _bulk_or_empty(
        self, output, data, fingerprint, repo_url, snapshot_id, on_prepared, command
    ):
        """``_bulk_load``, or, when the import fails, the database emptied
        again so the caller writes through transactions: a failed import
        never costs the analysis. Returns ``(stats or None, whether
        on_prepared ran)``."""
        ran = []

        def seen(payload, fingerprint):
            on_prepared(payload, fingerprint)
            ran.append(True)

        try:
            stats = await self._bulk_load(
                output,
                data,
                fingerprint,
                repo_url,
                snapshot_id,
                seen if on_prepared is not None else None,
                command,
            )
        except Exception as exc:  # noqa: BLE001 -- every failure falls back
            logger.warning(
                "Bulk import failed; emptying the database and writing through "
                "transactions instead: %s",
                exc,
            )
            try:
                await self._empty_again(command)
            except Exception as wipe:  # noqa: BLE001 -- reported with the cause
                raise RuntimeError(
                    f"Bulk import failed ({exc}) and the database could not be "
                    f"emptied again: {wipe}"
                ) from exc
            return None, bool(ran)
        return stats, bool(ran)

    async def _empty_again(self, command):
        """Import nothing, which replaces whatever a failed import left."""
        from .bulk_import import run_import, write_empty_set
        from .schema import setup_schema

        directory = Path(tempfile.mkdtemp(prefix="deepthought-import-"))
        try:
            write_empty_set(directory)
            deadline = time.monotonic() + self.config.bulk_import_timeout_seconds
            await asyncio.to_thread(
                run_import,
                command,
                directory,
                self.database,
                self.config.bulk_import_timeout_seconds,
            )
            await self._await_server(deadline)
            await setup_schema(
                self.driver,
                database=self.database,
                await_seconds=max(1, int(deadline - time.monotonic())),
            )
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        if not await self._database_empty():
            raise RuntimeError("The database still holds nodes")

    async def _bulk_load(
        self, output, data, fingerprint, repo_url, snapshot_id, on_prepared, command
    ):
        """Load the prepared snapshot offline, complete marker included, then
        reinstall the schema and check the stored counts like a transactional
        publication does. Returns ``None``, without calling ``on_prepared``,
        when the data has no exact import form (the caller then writes
        through transactions). ``on_prepared`` runs while the import does:
        the import is another process, so this one is free meanwhile."""
        from .bulk_import import Unrepresentable, run_import, write_import_set
        from .schema import setup_schema

        directory = Path(tempfile.mkdtemp(prefix="deepthought-import-"))
        try:
            marker = {
                "repo_url": repo_url,
                "snapshot_id": snapshot_id,
                "status": "complete",
                "content_hash": fingerprint,
                "tool_name": output.metadata.tool_name,
                "metadata_json": _canonical(data["metadata"]),
                "node_count": len(data["nodes"]),
                "relationship_count": len(data["relationships"]),
                "completed_at": int(time.time() * 1000),
            }
            try:
                await asyncio.to_thread(
                    _paused, write_import_set, data, marker, directory
                )
            except Unrepresentable:
                return None
            seen = (
                asyncio.ensure_future(
                    asyncio.to_thread(_paused, on_prepared, data, fingerprint)
                )
                if on_prepared is not None
                else None
            )
            try:
                deadline = time.monotonic() + self.config.bulk_import_timeout_seconds
                await asyncio.to_thread(
                    run_import,
                    command,
                    directory,
                    self.database,
                    self.config.bulk_import_timeout_seconds,
                )
                await self._await_server(deadline)
                # The import replaced the database, schema included.
                await setup_schema(
                    self.driver,
                    database=self.database,
                    await_seconds=max(1, int(deadline - time.monotonic())),
                )
            finally:
                if seen is not None:
                    await seen
            async with self.driver.session(database=self.database) as session:
                result = await session.run(
                    "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,status:'complete',content_hash:$fingerprint}) "
                    "OPTIONAL MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                    "WITH s, count(n) AS nodes "
                    "OPTIONAL MATCH (:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})-[r]->() "
                    "RETURN nodes, count(r) AS relationships",
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    fingerprint=fingerprint,
                )
                stored = await result.single()
            expected = (len(data["nodes"]), len(data["relationships"]))
            if stored is None or (stored["nodes"], stored["relationships"]) != expected:
                raise ValueError(
                    "Bulk-loaded snapshot does not match the import: "
                    + (
                        "no complete marker"
                        if stored is None
                        else f"{stored['nodes']} of {expected[0]} nodes, "
                        f"{stored['relationships']} of {expected[1]} relationships"
                    )
                )
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        return WriteStats(
            nodes_created=expected[0],
            relationships_created=expected[1],
            batch_count=1,
            snapshot_id=snapshot_id,
            bulk_loaded=True,
        )

    async def _await_server(self, deadline):
        """Wait for the restarted server to answer queries again."""
        while True:
            try:
                async with self.driver.session(database=self.database) as session:
                    result = await session.run("RETURN 1 AS ready")
                    await result.consume()
                return
            except Exception:  # noqa: BLE001 -- unavailable until it has started
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(0.5)

    async def _publish(self, session, output, data, fingerprint, repo_url, snapshot_id):
        scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
        token = uuid4().hex
        attempt = WriteStats(snapshot_id=snapshot_id)
        if await self._claim(session, scope, fingerprint, token) == "complete":
            attempt.reused = True
            return attempt
        try:
            # Whatever an abandoned writer of this snapshot left behind.
            await self._clear(session, scope, token)
            await self._write_nodes(session, data["nodes"], scope, token, attempt)
            await self._write_relationships(
                session, data["relationships"], scope, token, attempt
            )
            await self._complete(session, output, data, scope, token)
        except ClaimLost:
            # A writer that outlived its lease lost the snapshot to another
            # writer of the same snapshot, which publishes it.
            raise ValueError(
                "Snapshot publication was taken over by another writer after "
                "this one stopped writing for longer than its lease"
            ) from None
        except BaseException:
            await self._abandon(session, scope, token)
            raise
        return attempt

    async def _transaction(self, session, work):
        from neo4j import unit_of_work

        @unit_of_work(timeout=self.config.transaction_timeout_seconds)
        async def run(tx):
            return await work(tx)

        return await session.execute_write(run)

    async def _claim(self, session, scope, fingerprint, token):
        """Own the snapshot's marker, wait for a live writer of it, or find
        it complete. Returns ``complete`` or ``claimed``."""
        lease_ms = int(self.config.lease_seconds * 1000)

        async def claim(tx):
            result = await tx.run(
                "MERGE (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "ON CREATE SET s.status='writing',s.content_hash=$fingerprint,"
                "s.writer=$token,s.heartbeat=timestamp() "
                # Writing a property locks the marker for the rest of this
                # transaction, so a takeover below is decided alone. It must
                # not read the marker first: SET s.status=s.status read the
                # status before waiting for the lock and wrote it back,
                # turning a writer's just-committed 'complete' into 'writing'
                # with no writer, which the next writer then took over.
                "SET s._lock=true REMOVE s._lock "
                "RETURN s.status AS status,s.content_hash AS content_hash,"
                "s.writer AS writer,timestamp()-coalesce(s.heartbeat,0) AS idle",
                **scope,
                fingerprint=fingerprint,
                token=token,
            )
            marker = await result.single(strict=True)
            if marker["status"] == "complete":
                if marker["content_hash"] != fingerprint:
                    raise SnapshotConflict(
                        "Snapshot identity already contains different analysis facts"
                    )
                return "complete"
            if marker["status"] != "writing":
                raise ValueError("Snapshot marker has invalid state")
            if marker["writer"] == token:
                return "claimed"
            if marker["idle"] <= lease_ms:
                return "busy"
            result = await tx.run(
                "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "SET s.writer=$token,s.heartbeat=timestamp(),s.content_hash=$fingerprint",
                **scope,
                fingerprint=fingerprint,
                token=token,
            )
            await result.consume()
            return "claimed"

        while True:
            state = await self._transaction(session, claim)
            if state != "busy":
                return state
            # Another writer is publishing this snapshot now.
            await asyncio.sleep(min(1.0, self.config.lease_seconds / 10))

    async def _clear(self, session, scope, token, clearing=None):
        """Delete this snapshot's content (or that of the snapshot ``clearing``
        names) in bounded transactions while holding this snapshot's claim:
        relationships first, so no transaction detaches a hub."""
        for query, size in (
            (
                "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})-[r]->() "
                "WITH r LIMIT $limit DELETE r RETURN count(*) AS deleted",
                self.config.relationship_batch_size,
            ),
            (
                "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "WITH n LIMIT $limit DETACH DELETE n RETURN count(*) AS deleted",
                self.config.node_batch_size,
            ),
        ):
            while True:

                async def delete(tx, query=query, size=size):
                    await self._fence(tx, scope, token)
                    result = await tx.run(query, **(clearing or scope), limit=size)
                    return (await result.single(strict=True))["deleted"]

                if not await self._transaction(session, delete):
                    break

    async def _fence(self, tx, scope, token):
        result = await tx.run(
            _CLAIM + "SET s.heartbeat=timestamp() RETURN count(s) AS owned",
            **scope,
            token=token,
        )
        if not (await result.single(strict=True))["owned"]:
            raise ClaimLost()

    async def _abandon(self, session, scope, token):
        """Remove a failed write's content and marker; never another writer's."""
        try:
            await self._clear(session, scope, token)

            async def release(tx):
                result = await tx.run(_CLAIM + "DELETE s", **scope, token=token)
                await result.consume()

            await self._transaction(session, release)
        except Exception:  # noqa: BLE001 -- the write's own error is the one reported
            # A later writer of the snapshot clears it once the lease expires.
            pass

    async def _complete(self, session, output, data, scope, token):
        async def complete(tx):
            await self._fence(tx, scope, token)
            result = await tx.run(
                "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
                "RETURN count(n) AS nodes",
                **scope,
            )
            nodes = (await result.single(strict=True))["nodes"]
            result = await tx.run(
                "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})-[r]->() "
                "RETURN count(r) AS relationships",
                **scope,
            )
            relationships = (await result.single(strict=True))["relationships"]
            if (nodes, relationships) != (
                len(data["nodes"]),
                len(data["relationships"]),
            ):
                raise ValueError(
                    "Stored snapshot does not match the import: "
                    f"{nodes} of {len(data['nodes'])} nodes, {relationships} of "
                    f"{len(data['relationships'])} relationships"
                )
            result = await tx.run(
                _CLAIM + "SET s.status='complete',s.tool_name=$tool_name,"
                "s.metadata_json=$metadata_json,s.node_count=$node_count,"
                "s.relationship_count=$relationship_count,s.completed_at=timestamp() "
                "REMOVE s.writer,s.heartbeat",
                **scope,
                token=token,
                tool_name=output.metadata.tool_name,
                metadata_json=_canonical(data["metadata"]),
                node_count=len(data["nodes"]),
                relationship_count=len(data["relationships"]),
            )
            await result.consume()

        await self._transaction(session, complete)

    async def _write_nodes(self, session, nodes, scope, token, stats):
        groups = {}
        for node in nodes:
            groups.setdefault(tuple(node["labels"]), []).append(node)
        for labels, group in groups.items():
            for batch in _batches(
                group, self.config.node_batch_size, self.config.batch_bytes
            ):

                async def write(tx, labels=labels, batch=batch):
                    await self._fence(tx, scope, token)
                    result = await tx.run(
                        "UNWIND $nodes AS node CREATE (n:"
                        + ":".join(labels)
                        + ") SET n=node.properties",
                        nodes=batch,
                    )
                    return (await result.consume()).counters.nodes_created

                stats.nodes_created += await self._transaction(session, write)
                stats.batch_count += 1

    async def _write_relationships(self, session, relationships, scope, token, stats):
        groups = {}
        for rel in relationships:
            groups.setdefault(rel["type"], []).append(rel)
        for kind, group in groups.items():
            for batch in _batches(
                group, self.config.relationship_batch_size, self.config.batch_bytes
            ):

                async def write(tx, kind=kind, batch=batch):
                    await self._fence(tx, scope, token)
                    result = await tx.run(
                        "UNWIND $relationships AS rel "
                        "MATCH (source:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id,qualified_name:rel.source}) "
                        "MATCH (target:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id,qualified_name:rel.target}) "
                        "CREATE (source)-[r:"
                        + kind
                        + "]->(target) SET r=rel.properties "
                        "SET r._dt_edge_id=rel.edge_id RETURN count(r) AS written",
                        relationships=batch,
                        **scope,
                    )
                    count = (await result.single(strict=True))["written"]
                    if count != len(batch):
                        raise ValueError(
                            "Relationship write did not resolve every endpoint"
                        )
                    return count

                stats.relationships_created += await self._transaction(session, write)
                stats.batch_count += 1


# The most records (as a share of the new graph's) a replacement changes
# before a full write is used instead.
REPLACE_SHARE = 0.25


class TooManyChanges(ValueError):
    """So much changed that writing the graph afresh is cheaper."""


def record_keys(data):
    """What identifies each record of a prepared payload apart from its
    snapshot: ``({qualified_name: digest of labels and properties},
    {edge_id: source qualified_name})``. A record whose key is unchanged
    between two payloads is stored the same way in both (``edge_id`` already
    digests a relationship's type, endpoints and properties)."""
    nodes = {}
    for node in data["nodes"]:
        properties = dict(node["properties"])
        properties.pop("snapshot_id", None)
        nodes[properties["qualified_name"]] = sha256(
            _canonical([node["labels"], properties]).encode()
        ).digest()[:16]
    edges = {rel["edge_id"]: rel["source"] for rel in data["relationships"]}
    return nodes, edges


async def _replace(writer, session, output, data, fingerprint, scope, previous):
    """Turn the complete snapshot ``previous`` names into the one ``data``
    describes, in place: delete the records ``data`` lacks or changed,
    move the rest to the new snapshot identity, write the new ones, and
    complete the new marker only once the stored counts match. The result is
    stored exactly as a full write of ``data`` stores it.

    ``previous`` is ``{"snapshot_id", "content_hash", "nodes", "edges"}``
    with the stored snapshot's ``record_keys``. The stats count the records
    written as created and those kept (moved) as updated."""
    old = {"repo_url": scope["repo_url"], "snapshot_id": previous["snapshot_id"]}
    old_nodes, old_edges = previous["nodes"], previous["edges"]
    new_nodes, new_edges = record_keys(data)
    removed_nodes = [
        name for name, key in old_nodes.items() if new_nodes.get(name) != key
    ]
    # Relationships of a node deleted here go with it (DETACH DELETE).
    gone = set(removed_nodes)
    removed_edges = {}
    for edge_id, source in old_edges.items():
        if edge_id not in new_edges and source not in gone:
            removed_edges.setdefault(source, []).append(edge_id)
    added_nodes = [
        node
        for node in data["nodes"]
        if old_nodes.get(node["properties"]["qualified_name"])
        != new_nodes[node["properties"]["qualified_name"]]
    ]
    added_edges = [
        rel
        for rel in data["relationships"]
        if rel["edge_id"] not in old_edges
        or rel["source"] in gone
        or rel["target"] in gone
    ]
    changes = (
        len(removed_nodes)
        + sum(map(len, removed_edges.values()))
        + len(added_nodes)
        + len(added_edges)
    )
    if changes > (len(new_nodes) + len(new_edges)) * REPLACE_SHARE:
        # Deleting and writing records one by one costs about twice what
        # writing them afresh does: past this share a full write is cheaper.
        raise TooManyChanges(
            f"{changes} records change of {len(new_nodes) + len(new_edges)}"
        )
    token = uuid4().hex
    stats = WriteStats(snapshot_id=scope["snapshot_id"])

    async def claim(tx):
        # The old snapshot stops being complete in the same transaction that
        # claims the new one, so no reader sees either half-way.
        result = await tx.run(
            "MATCH (s:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$old,"
            "status:'complete',content_hash:$old_hash}) "
            "OPTIONAL MATCH (t:AnalysisSnapshot {repo_url:$repo_url,"
            "snapshot_id:$snapshot_id}) "
            "WITH s, t WHERE t IS NULL DELETE s "
            "CREATE (n:AnalysisSnapshot {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "status:'writing',content_hash:$fingerprint,writer:$token,"
            "heartbeat:timestamp()}) RETURN count(n) AS claimed",
            **scope,
            old=previous["snapshot_id"],
            old_hash=previous["content_hash"],
            fingerprint=fingerprint,
            token=token,
        )
        return (await result.single(strict=True))["claimed"]

    if not await writer._transaction(session, claim):
        raise ValueError("The previous snapshot is no longer the one to replace")

    async def batched(query, rows, size, **parameters):
        for start in range(0, len(rows), size):

            async def work(tx, batch=rows[start : start + size]):
                await writer._fence(tx, scope, token)
                await (await tx.run(query, rows=batch, **old, **parameters)).consume()

            await writer._transaction(session, work)

    try:
        # Whatever an abandoned writer of the new snapshot left behind.
        await writer._clear(session, scope, token)
        # Each source's relationships are looked at once, however many of
        # them go.
        await batched(
            "UNWIND $rows AS row "
            "MATCH (:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:row.source})-[r]->() WHERE r._dt_edge_id IN row.ids "
            "DELETE r",
            [{"source": source, "ids": ids} for source, ids in removed_edges.items()],
            max(1, writer.config.relationship_batch_size // 10),
        )
        await batched(
            "UNWIND $rows AS name "
            "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id,"
            "qualified_name:name}) DETACH DELETE n",
            removed_nodes,
            writer.config.node_batch_size,
        )
        while True:

            async def move(tx):
                await writer._fence(tx, scope, token)
                result = await tx.run(
                    "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$old}) "
                    "WITH n LIMIT $limit SET n.snapshot_id=$snapshot_id "
                    "RETURN count(n) AS moved",
                    **scope,
                    old=previous["snapshot_id"],
                    limit=writer.config.node_batch_size,
                )
                return (await result.single(strict=True))["moved"]

            if not await writer._transaction(session, move):
                break
        await writer._write_nodes(session, added_nodes, scope, token, stats)
        await writer._write_relationships(session, added_edges, scope, token, stats)
        await writer._complete(session, output, data, scope, token)
    except ClaimLost:
        raise ValueError(
            "Snapshot publication was taken over by another writer after "
            "this one stopped writing for longer than its lease"
        ) from None
    except BaseException:
        # Neither snapshot is complete now: what is left of both goes.
        await writer._clear(session, scope, token, clearing=old)
        await writer._abandon(session, scope, token)
        raise
    stats.nodes_updated = len(new_nodes) - len(added_nodes)
    stats.relationships_updated = len(new_edges) - len(added_edges)
    return stats
