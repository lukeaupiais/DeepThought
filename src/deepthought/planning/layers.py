"""Layers: changed code kept beside a shared snapshot, like git branches.

The extracted snapshot is shared and never written to. A layer holds only the
nodes that changed: a copy of a changed node under the same key
(``qualified_name``), a new node, or a tombstone (``deleted: true``). Layers
stack: a layer sits ``ON`` a snapshot or on another layer.

A changed node owns its outgoing links, the way a file owns its contents in
git. When a node is copied into a layer, the links that point at it are
copied too and re-pointed at the copy, so a link is visible in a checkout
exactly when both of its ends are (``checkout_cypher``).

In Neo4j:

    (:Layer {layer_id, repo_url, name, owner, shared, version, notes, base})
        -[:ON]->(:AnalysisSnapshot | :Layer)
    layer code nodes: the source's labels, snapshot_id 'layer:<id>',
        layer_id, qualified_name (the key), reason, deleted
    layer links: LAYER_<the source's type>, its properties, layer_id, reason;
        `_dt_incoming: true` on copies of links that point at a changed node
    (:Decision {layer_id, decision_id, title, markdown, status})-[:ABOUT]->code
    (:Layer)-[:CLEARS {key, reason}]->code
"""

from __future__ import annotations

import json
from uuid import uuid4

from ..query import checkout_cypher

_LAYER_SNAPSHOT = "layer:"
# A layer's links are stored as LAYER_<type>, so code that walks the shared
# snapshot by link type never steps into a layer; checkouts read both.
LINK_PREFIX = checkout_cypher.LINK_PREFIX
_BASE_TYPE = (
    "CASE WHEN type(r) STARTS WITH 'LAYER_' THEN substring(type(r), 6) ELSE type(r) END"
)


async def _run(service, query, **params):
    async with service.driver.session(database=service.database) as session:
        result = await session.run(query, params)
        return await result.data()


def _snap(layer_id):
    return _LAYER_SNAPSHOT + layer_id


# ------------------------------------------------------------------ layers


async def create_layer(
    service, repo_url, on, name, owner, *, shared=False, notes="", layer_id=None
) -> str:
    """Open a layer on a snapshot id or on another layer's id."""
    layer_id = layer_id or "L" + uuid4().hex[:12]
    parent = await _run(
        service,
        "OPTIONAL MATCH (l:Layer {layer_id:$on}) "
        "OPTIONAL MATCH (s:AnalysisSnapshot {repo_url:$repo, snapshot_id:$on}) "
        "RETURN l.base AS base, s.snapshot_id AS snapshot",
        on=on,
        repo=repo_url,
    )
    row = parent[0]
    base = row["base"] or row["snapshot"]
    if base is None:
        raise ValueError(f"No snapshot or layer {on!r} for {repo_url}")
    await _run(
        service,
        "CREATE (l:Layer {layer_id:$id, repo_url:$repo, name:$name, owner:$owner,"
        " shared:$shared, version:0, notes:$notes, base:$base, on:$on})"
        " WITH l OPTIONAL MATCH (p:Layer {layer_id:$on})"
        " OPTIONAL MATCH (s:AnalysisSnapshot {repo_url:$repo, snapshot_id:$on})"
        " FOREACH (x IN [n IN [p, s] WHERE n IS NOT NULL] | CREATE (l)-[:ON]->(x))",
        id=layer_id,
        repo=repo_url,
        name=name,
        owner=owner,
        shared=shared,
        notes=notes,
        base=base,
        on=on,
    )
    return layer_id


async def layer(service, layer_id) -> dict:
    rows = await _run(
        service, "MATCH (l:Layer {layer_id:$id}) RETURN properties(l) AS l", id=layer_id
    )
    if not rows:
        raise ValueError(f"No layer {layer_id!r}")
    return rows[0]["l"]


async def chain(service, layer_id) -> list[str]:
    """The layer ids from this layer to the snapshot, nearest first."""
    out, current = [], layer_id
    while current is not None:
        info = await layer(service, current)
        out.append(current)
        current = info["on"] if info["on"] != info["base"] else None
    return out


# -------------------------------------------------------------- visibility


async def _versions(service, info, layers, keys):
    """{key: [(chain index, elementId, deleted)]} for keys, nearest first."""
    rows = await _run(
        service,
        "MATCH (n:GraphNode) WHERE n.repo_url = $repo AND n.snapshot_id IN $snaps"
        " AND n.qualified_name IN $keys"
        " RETURN n.qualified_name AS key, n.snapshot_id AS snap,"
        " elementId(n) AS id, coalesce(n.deleted, false) AS deleted",
        repo=info["repo_url"],
        snaps=[_snap(x) for x in layers] + [info["base"]],
        keys=list(keys),
    )
    order = {_snap(x): i for i, x in enumerate(layers)}
    order[info["base"]] = len(layers)
    found = {}
    for row in rows:
        found.setdefault(row["key"], []).append(
            (order[row["snap"]], row["id"], row["deleted"])
        )
    for versions in found.values():
        versions.sort()
    return found


async def visibility(service, layer_id) -> dict:
    """The parameters that make a rewritten query read this checkout."""
    layers = await chain(service, layer_id)
    info = await layer(service, layer_id)
    rows = await _run(
        service,
        "MATCH (n:GraphNode) WHERE n.repo_url = $repo AND n.snapshot_id IN $snaps"
        " AND n.qualified_name IS NOT NULL RETURN DISTINCT n.qualified_name AS key",
        repo=info["repo_url"],
        snaps=[_snap(x) for x in layers],
    )
    touched = {r["key"] for r in rows}
    versions = await _versions(service, info, layers, touched)
    visible = {
        v[0][1]
        for v in versions.values()
        if v and not v[0][2] and v[0][0] < len(layers)
    }
    own = await _run(
        service,
        "MATCH (l:Layer) WHERE l.layer_id IN $layers RETURN elementId(l) AS id"
        " UNION MATCH (d:Decision) WHERE d.layer_id IN $layers RETURN elementId(d) AS id",
        layers=layers,
    )
    visible |= {r["id"] for r in own}
    return checkout_cypher.checkout_params(
        info["repo_url"], info["base"], touched, visible
    )


async def query(service, layer_id, cypher, parameters=None):
    """Run a read query on the checkout of ``layer_id``."""
    params = dict(parameters or {})
    params.update(await visibility(service, layer_id))
    return await _run(service, checkout_cypher.rewrite(cypher), **params)


async def resolve(service, layer_id, keys) -> dict:
    """{key: visible node properties, or None when absent or deleted}."""
    layers = await chain(service, layer_id)
    info = await layer(service, layer_id)
    versions = await _versions(service, info, layers, keys)
    ids = {k: v[0][1] for k, v in versions.items() if v and not v[0][2]}
    rows = await _run(
        service,
        "MATCH (n) WHERE elementId(n) IN $ids RETURN n.qualified_name AS key,"
        " properties(n) AS props",
        ids=list(ids.values()),
    )
    found = {r["key"]: r["props"] for r in rows}
    return {k: found.get(k) for k in keys}


# ------------------------------------------------------------------ edits


_COPY = """
UNWIND $rows AS row
MATCH (v) WHERE elementId(v) = row.source
CREATE (c)
SET c = properties(v), c.snapshot_id = $snap, c.layer_id = $layer
SET c:$(labels(v))
RETURN row.key AS key, elementId(c) AS id
"""

_COPY_OUT = """
UNWIND $rows AS row
MATCH (v)-[r]->(t) WHERE elementId(v) = row.source
  AND NOT coalesce(r._dt_incoming, false)
MATCH (c) WHERE elementId(c) = row.copy
WITH c, r, coalesce($remap[t.qualified_name], elementId(t)) AS target
MATCH (x) WHERE elementId(x) = target
CREATE (c)-[n:$('LAYER_' + CASE WHEN type(r) STARTS WITH 'LAYER_' THEN substring(type(r), 6) ELSE type(r) END)]->(x)
SET n = properties(r), n.layer_id = $layer
"""

# Links into a copied node from nodes that stay as they are; links from
# nodes copied in the same batch come with those nodes' outgoing links.
_COPY_IN = """
UNWIND $rows AS row
MATCH (s)-[r]->(v) WHERE elementId(v) = row.source
  AND NOT coalesce(s.qualified_name, '') IN $batch
  AND (elementId(s) IN $visible
       OR (s.snapshot_id = $base AND s.repo_url = $repo
           AND NOT coalesce(s.qualified_name, '') IN $touched))
MATCH (c) WHERE elementId(c) = row.copy
CREATE (s)-[n:$('LAYER_' + CASE WHEN type(r) STARTS WITH 'LAYER_' THEN substring(type(r), 6) ELSE type(r) END)]->(c)
SET n = properties(r), n.layer_id = $layer, n._dt_incoming = true
"""


async def _own(service, layer_id, info, layers, keys) -> dict:
    """{key: this layer's copy}, copying each key's visible version first."""
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    versions = await _versions(service, info, layers, keys)
    out, sources = {}, []
    for key in keys:
        found = versions.get(key) or []
        if found and found[0][0] == 0:
            out[key] = found[0][1]
            continue
        if not found or found[0][2]:
            raise ValueError(f"No visible node {key!r} to change")
        sources.append({"key": key, "source": found[0][1]})
    if not sources:
        return out
    view = await visibility(service, layer_id)
    copies = await _run(
        service, _COPY, rows=sources, snap=_snap(layer_id), layer=layer_id
    )
    made = {r["key"]: r["id"] for r in copies}
    out.update(made)
    rows = [{"source": x["source"], "copy": made[x["key"]]} for x in sources]
    remap = {**await _remap(service, info, layers), **made}
    await _run(service, _COPY_OUT, rows=rows, remap=remap, layer=layer_id)
    await _run(
        service,
        _COPY_IN,
        rows=rows,
        batch=list(made),
        layer=layer_id,
        repo=info["repo_url"],
        visible=view["__dt_visible"],
        base=view["__dt_base"],
        touched=view["__dt_touched"],
    )
    return out


async def _remap(service, info, layers):
    """{key: elementId of the nearest version} for keys layers touched."""
    rows = await _run(
        service,
        "MATCH (n:GraphNode) WHERE n.repo_url = $repo AND n.snapshot_id IN $snaps"
        " AND n.qualified_name IS NOT NULL RETURN DISTINCT n.qualified_name AS key",
        repo=info["repo_url"],
        snaps=[_snap(x) for x in layers],
    )
    versions = await _versions(service, info, layers, {r["key"] for r in rows})
    return {k: v[0][1] for k, v in versions.items() if v and v[0][0] < len(layers)}


async def _targets(service, info, layers, keys) -> dict:
    versions = await _versions(service, info, layers, set(keys))
    missing = [k for k in keys if not versions.get(k)]
    if missing:
        raise ValueError(f"No node {missing[0]!r} to link to")
    return {k: versions[k][0][1] for k in keys}


async def edit_layer(service, layer_id, ops) -> list[dict]:
    """Apply edits to a layer. Each op is one of

    {"op": "change", "key", "props"?, "links"?, "reason"}
    {"op": "add", "key", "labels", "props"?, "links"?, "reason"}
    {"op": "delete", "key", "reason"}
    {"op": "link" | "unlink", "key", "type", "to", "props"?, "reason"}

    ``links`` is the node's whole outgoing list: [{"type", "to", "props"?}].
    The ops are applied together in one batch: new nodes first, then copies
    of the changed ones, then properties, deletions and links.
    """
    info = await layer(service, layer_id)
    layers = await chain(service, layer_id)
    adds = [op for op in ops if op["op"] == "add"]
    if adds:
        rows = [
            {
                "key": op["key"],
                "props": op.get("props") or {},
                "labels": sorted(set(op.get("labels") or []) | {"GraphNode"}),
                "reason": op.get("reason"),
            }
            for op in adds
        ]
        await _run(
            service,
            "UNWIND $rows AS row CREATE (c) SET c = row.props,"
            " c.qualified_name = row.key, c.repo_url = $repo, c.snapshot_id = $snap,"
            " c.layer_id = $layer, c.reason = row.reason SET c:$(row.labels)",
            rows=rows,
            repo=info["repo_url"],
            snap=_snap(layer_id),
            layer=layer_id,
        )
    nodes = await _own(service, layer_id, info, layers, [op["key"] for op in ops])
    sets = [
        {
            "id": nodes[op["key"]],
            "props": op.get("props") if op["op"] == "change" else None,
            "reason": op.get("reason"),
            "deleted": op["op"] == "delete",
        }
        for op in ops
        if op["op"] != "add"
        and (op.get("reason") is not None or op.get("props") or op["op"] == "delete")
    ]
    if sets:
        await _run(
            service,
            "UNWIND $rows AS row MATCH (c) WHERE elementId(c) = row.id"
            " SET c += coalesce(row.props, {})"
            " SET c.reason = coalesce(row.reason, c.reason)"
            " FOREACH (_ IN CASE WHEN row.deleted THEN [1] ELSE [] END |"
            "   SET c.deleted = true)",
            rows=sets,
        )
    cut = [
        nodes[op["key"]]
        for op in ops
        if op["op"] == "delete"
        or (op["op"] in {"change", "add"} and op.get("links") is not None)
    ]
    if cut:
        await _run(
            service,
            "MATCH (c)-[r]->() WHERE elementId(c) IN $ids"
            " AND NOT coalesce(r._dt_incoming, false) DELETE r",
            ids=cut,
        )
    new_links, gone = [], []
    for op in ops:
        if op["op"] in {"change", "add"}:
            for link in op.get("links") or ():
                new_links.append((op, link))
        if op["op"] == "link":
            new_links.append((op, op))
        if op["op"] == "unlink":
            gone.append(op)
    targets = await _targets(
        service, info, layers, [x["to"] for _, x in new_links] + [x["to"] for x in gone]
    )
    if new_links:
        await _run(
            service,
            "UNWIND $rows AS row MATCH (c) WHERE elementId(c) = row.id"
            " MATCH (t) WHERE elementId(t) = row.to"
            " CREATE (c)-[r:$('LAYER_' + row.type)]->(t) SET r = row.props, r.layer_id = $layer,"
            " r.reason = row.reason",
            rows=[
                {
                    "id": nodes[op["key"]],
                    "to": targets[link["to"]],
                    "type": link["type"],
                    "props": link.get("props") or {},
                    "reason": op.get("reason"),
                }
                for op, link in new_links
            ],
            layer=layer_id,
        )
    if gone:
        await _run(
            service,
            "UNWIND $rows AS row MATCH (c)-[r]->(t) WHERE elementId(c) = row.id"
            " AND elementId(t) = row.to AND type(r) IN [row.type, 'LAYER_' + row.type]"
            " AND NOT coalesce(r._dt_incoming, false) DELETE r",
            rows=[
                {"id": nodes[op["key"]], "to": targets[op["to"]], "type": op["type"]}
                for op in gone
            ],
        )
    await _run(
        service,
        "MATCH (l:Layer {layer_id:$id}) SET l.version = l.version + 1",
        id=layer_id,
    )
    return [{"op": op["op"], "key": op["key"], "node": nodes[op["key"]]} for op in ops]


async def set_decision(
    service, layer_id, title, markdown, status="proposed", about=(), decision_id=None
) -> str:
    decision_id = decision_id or "D" + uuid4().hex[:10]
    found = await resolve(service, layer_id, list(about))
    fingerprints = {k: (v or {}).get("fingerprint") for k, v in found.items()}
    view = await visibility(service, layer_id)
    await _run(
        service,
        "MERGE (d:Decision {layer_id:$layer, decision_id:$id})"
        " SET d.title = $title, d.markdown = $markdown, d.status = $status,"
        " d.fingerprints = $fps"
        " WITH d OPTIONAL MATCH (d)-[old:ABOUT]->() DELETE old"
        " WITH DISTINCT d UNWIND $about AS key"
        " MATCH (n:GraphNode {repo_url:$repo, qualified_name:key})"
        " WHERE elementId(n) IN $visible"
        "  OR (n.snapshot_id = $base AND NOT key IN $touched)"
        " CREATE (d)-[:ABOUT {key:key}]->(n)",
        layer=layer_id,
        id=decision_id,
        title=title,
        markdown=markdown,
        status=status,
        fps=json.dumps(fingerprints, sort_keys=True),
        about=list(about),
        repo=(await layer(service, layer_id))["repo_url"],
        visible=view["__dt_visible"],
        base=view["__dt_base"],
        touched=view["__dt_touched"],
    )
    return decision_id


async def clear(service, layer_id, keys, reason) -> list[str]:
    """Record that reached places need no change, with the reason."""
    view = await visibility(service, layer_id)
    rows = await _run(
        service,
        "MATCH (l:Layer {layer_id:$layer}) UNWIND $keys AS key"
        " MATCH (n:GraphNode {repo_url:$repo, qualified_name:key})"
        " WHERE elementId(n) IN $visible"
        "  OR (n.snapshot_id = $base AND NOT key IN $touched)"
        " MERGE (l)-[c:CLEARS {key:key}]->(n) SET c.reason = $reason"
        " RETURN key",
        layer=layer_id,
        keys=list(keys),
        reason=reason,
        repo=(await layer(service, layer_id))["repo_url"],
        visible=view["__dt_visible"],
        base=view["__dt_base"],
        touched=view["__dt_touched"],
    )
    return [r["key"] for r in rows]


# -------------------------------------------------------------------- diff


async def layer_diff(service, layer_id) -> dict:
    """What this layer changes against what it sits on."""
    info = await layer(service, layer_id)
    layers = await chain(service, layer_id)
    parent = layers[1:]
    rows = await _run(
        service,
        "MATCH (c:GraphNode {repo_url:$repo, snapshot_id:$snap})"
        " WHERE c.qualified_name IS NOT NULL"
        " OPTIONAL MATCH (c)-[r]->(t) WHERE NOT coalesce(r._dt_incoming, false)"
        " RETURN c.qualified_name AS key, labels(c) AS labels, properties(c) AS props,"
        " collect(CASE WHEN r IS NULL THEN NULL ELSE"
        "  {type:"
        + _BASE_TYPE
        + ", to:t.qualified_name, reason:r.reason} END) AS links",
        snap=_snap(layer_id),
        repo=info["repo_url"],
    )
    keys = [r["key"] for r in rows]
    before = await _versions(service, info, parent, keys)
    before_ids = {k: v[0][1] for k, v in before.items() if v and not v[0][2]}
    old_links = await _run(
        service,
        "MATCH (n)-[r]->(t) WHERE elementId(n) IN $ids"
        " AND NOT coalesce(r._dt_incoming, false)"
        " RETURN n.qualified_name AS key, " + _BASE_TYPE + " AS type,"
        " t.qualified_name AS to",
        ids=list(before_ids.values()),
    )
    old = {}
    for link in old_links:
        old.setdefault(link["key"], set()).add((link["type"], link["to"]))
    nodes, links = [], []
    for row in rows:
        props, key = row["props"], row["key"]
        if props.get("deleted"):
            role = "deleted"
        elif key in before_ids:
            role = "changed"
        else:
            role = "added"
        mine = {(x["type"], x["to"]): x.get("reason") for x in row["links"]}
        nodes.append(
            {
                "key": key,
                "role": role,
                "labels": [x for x in row["labels"] if x != "GraphNode"],
                "label": next((x for x in row["labels"] if x != "GraphNode"), None),
                "name": props.get("name"),
                "file": props.get("file_path") or props.get("path"),
                "line": props.get("start_line") or props.get("line"),
                "fingerprint": props.get("fingerprint"),
                "reason": props.get("reason"),
                # A plan layer's own words: the change a step writes, and
                # the verdict a reached place was given (plan_layer).
                "change": props.get("plan_change"),
                "verdict": props.get("plan_verdict"),
                "links": [{"type": t, "to": to} for (t, to) in sorted(mine)],
            }
        )
        was = old.get(key, set()) if role != "added" else set()
        now = set(mine) if role != "deleted" else set()
        for t, to in sorted(now - was):
            links.append(
                {
                    "from_key": key,
                    "to_key": to,
                    "type": t,
                    "role": "added",
                    "reason": mine.get((t, to)),
                }
            )
        for t, to in sorted(was - now):
            links.append(
                {
                    "from_key": key,
                    "to_key": to,
                    "type": t,
                    "role": "deleted",
                    "reason": props.get("reason"),
                }
            )
    decisions = await _run(
        service,
        "MATCH (d:Decision {layer_id:$layer}) OPTIONAL MATCH (d)-[a:ABOUT]->()"
        " RETURN d.decision_id AS id, d.title AS title, d.status AS status,"
        " d.markdown AS markdown, d.fingerprints AS fingerprints,"
        " collect(DISTINCT a.key) AS about",
        layer=layer_id,
    )
    for d in decisions:
        d["fingerprints"] = json.loads(d["fingerprints"] or "{}")
    clears = await _run(
        service,
        "MATCH (:Layer {layer_id:$layer})-[c:CLEARS]->() RETURN c.key AS key,"
        " c.reason AS reason",
        layer=layer_id,
    )
    return {
        "layer": {
            "layer_id": layer_id,
            "name": info.get("name"),
            "notes": info.get("notes"),
            "on": info.get("on"),
            "version": info.get("version"),
        },
        "nodes": sorted(nodes, key=lambda n: n["key"]),
        "links": links,
        "decisions": decisions,
        "clears": [c["key"] for c in clears],
        "clear_reasons": {c["key"]: c["reason"] for c in clears},
    }
