"""Read a stored snapshot back as record digests, in parallel worker processes.

Decoding query results and hashing them is CPU-bound Python, so one process
reading a graph of hundreds of thousands of records spends tens of seconds.
The nodes are split into disjoint ``qualified_name`` ranges that together
cover every string; each worker process reads its range's nodes and the
relationships leaving them, digests every record the same way the evaluation
digests the prepared payload, and hands the digests back. Credentials go to
the workers on standard input, never on their command line.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import _digest

_NODES = (
    "MATCH (n:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id}) "
    "WHERE ($low IS NULL OR n.qualified_name >= $low) "
    "AND ($high IS NULL OR n.qualified_name < $high) "
    "RETURN labels(n) AS labels, properties(n) AS properties"
)
_EDGES = (
    "MATCH (a:GraphNode {repo_url:$repo_url,snapshot_id:$snapshot_id})-[r]->(b) "
    "WHERE ($low IS NULL OR a.qualified_name >= $low) "
    "AND ($high IS NULL OR a.qualified_name < $high) "
    "RETURN a.qualified_name AS source,b.qualified_name AS target,type(r) AS type,"
    "properties(r) AS properties,b.repo_url AS target_repo,"
    "b.snapshot_id AS target_snapshot"
)
# Below this many records one worker reads everything (starting more costs
# more than it saves).
_PER_WORKER = 20_000


def ranges(sorted_names, records):
    """``[low, high)`` bounds (``None`` = open) splitting ``sorted_names`` into
    one range per worker; the ranges cover every possible name."""
    workers = max(1, min(os.cpu_count() or 1, 8, records // _PER_WORKER))
    bounds = [
        sorted_names[len(sorted_names) * number // workers]
        for number in range(1, workers)
    ]
    bounds = sorted(set(bounds))
    edges = [None, *bounds, None]
    return list(zip(edges, edges[1:]))


def read_digests(settings, repo_url, snapshot_id, bounds, timeout):
    """Sorted node and relationship digests of the stored snapshot."""
    package = str(Path(__file__).resolve().parents[2])
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [package, *filter(None, [environment.get("PYTHONPATH")])]
    )
    workers = []
    for low, high in bounds:
        # Each worker writes to a file of its own: a pipe read only after the
        # earlier workers finish would hold it back once full.
        out, err = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        worker = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from deepthought.evaluation.readback import _worker; _worker()",
            ],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
            env=environment,
        )
        worker.stdin.write(
            json.dumps(
                {
                    "settings": settings,
                    "scope": {"repo_url": repo_url, "snapshot_id": snapshot_id},
                    "low": low,
                    "high": high,
                    "timeout": timeout,
                }
            ).encode()
        )
        worker.stdin.close()
        workers.append((worker, out, err))
    nodes, edges, errors = [], [], []
    for worker, out, err in workers:
        worker.wait()
        out.seek(0)
        err.seek(0)
        output, error = out.read(), err.read()
        out.close()
        err.close()
        if worker.returncode:
            errors.append(error.decode(errors="replace").strip()[-2000:])
            continue
        for line in output.decode().splitlines():
            kind, value = line.split(" ", 1)
            if kind == "N":
                nodes.append(value)
            elif kind == "E":
                edges.append(value)
            else:
                errors.append(value)
    if errors:
        raise ValueError(errors[0])
    nodes.sort()
    edges.sort()
    return nodes, edges


def _worker():
    from neo4j import GraphDatabase

    job = json.loads(sys.stdin.read())
    settings, scope = job["settings"], job["scope"]
    parameters = {**scope, "low": job["low"], "high": job["high"]}
    out = sys.stdout
    with GraphDatabase.driver(
        settings["uri"], auth=(settings["user"], settings["password"])
    ) as driver:
        with driver.session(database=settings.get("database", "neo4j")) as session:
            with session.begin_transaction(timeout=job["timeout"]) as tx:
                for row in tx.run(_NODES, parameters):
                    digest = _digest(
                        {
                            "labels": sorted(row["labels"]),
                            "properties": dict(row["properties"]),
                        }
                    )
                    out.write("N " + digest + "\n")
                for record in tx.run(_EDGES, parameters):
                    row = dict(record)
                    if (
                        row.pop("target_repo") != scope["repo_url"]
                        or row.pop("target_snapshot") != scope["snapshot_id"]
                    ):
                        out.write("X Neo4j relationship escapes the prepared graph\n")
                        return
                    out.write("E " + _digest(row) + "\n")
                tx.rollback()
