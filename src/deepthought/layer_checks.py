"""Checks a plan layer gets: decisions that went stale, contracts it
changes without changing their other side, and architecture rules its new
links break.

A layer holds only the nodes it changes, adds or deletes, each with the
full list of its outgoing links, plus decisions about code and the places
it cleared (checked, not affected). Every check here reads that change set
in the shape ``layer_diff`` returns::

    {"layer": {...},
     "nodes": [{"key", "labels", "name", "file", "line", "role": added|changed|deleted,
                "fingerprint", "links": [{"type", "to"}], "reason"}],
     "decisions": [{"id", "title", "status", "about": [key],
                    "fingerprints": {key: fingerprint}}],
     "clears": [{"key", "reason"}]}

Nothing here depends on a language, framework or repository: decisions use
the code fingerprint every declaration has, contracts are the graph's
Contract nodes and the HANDLES/REQUESTS/PUBLISHES/CONSUMES links every
service reader writes, and rules are the repository's own rule file.
"""

from __future__ import annotations

from . import arch_rules

# Code -> contract links: one side serves the contract, the other uses it.
CONTRACT_LINKS = ("HANDLES", "REQUESTS", "PUBLISHES", "CONSUMES")


def touched(diff):
    """Keys of every node the layer changes, adds or deletes."""
    return {n["key"] for n in diff.get("nodes") or ()}


def cleared(diff):
    return {c["key"] for c in diff.get("clears") or ()}


# ---------------------------------------------------------------- decisions


def stale_decisions(diff, now):
    """Decisions whose code is no longer what they were made about.

    ``now`` maps each ``about`` key to the fingerprint the code has in the
    layer's current view (layer copy first, then the shared graph), or
    ``None`` where no code has that key any more. A decision is stale when a
    target is gone or its fingerprint differs from the one recorded when the
    decision was set; a target the decision recorded no fingerprint for
    (code the layer adds) is stale only once it is gone.
    Returns ``[{id, title, reasons: [str]}]``.
    """
    out = []
    for d in diff.get("decisions") or ():
        if d.get("status") in ("superseded", "rejected"):
            continue
        recorded = d.get("fingerprints") or {}
        reasons = []
        for key in d.get("about") or ():
            if key not in now or now[key] is None:
                reasons.append(f"{key}: no longer in the code")
            elif recorded.get(key) and now[key] != recorded[key]:
                reasons.append(f"{key}: code changed since the decision")
        if reasons:
            out.append({"id": d.get("id"), "title": d.get("title"), "reasons": reasons})
    return out


def follow(lost, recorded, candidates):
    """Where code a decision was about went: ``lost`` is the key no longer
    found, ``recorded`` its fingerprint at decision time, ``candidates``
    ``{key: fingerprint}`` of declarations that are new in the current view.
    The unique new declaration with the same fingerprint, else ``None``
    (twins are ambiguous, and similar-but-edited code is not followed)."""
    if not recorded:
        return None
    hits = [k for k, fp in candidates.items() if fp == recorded and k != lost]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- contracts

_CONTRACT_SIDES = """
UNWIND $keys AS key
MATCH (c:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id,
                   qualified_name: key})
OPTIONAL MATCH (u)-[r]->(c)
WHERE type(r) IN $links AND u.repo_url = $repo_url
  AND u.snapshot_id = $snapshot_id
RETURN key, coalesce(c.contract_kind, 'Contract') AS kind, c.name AS name,
       collect(DISTINCT CASE WHEN u IS NULL THEN NULL ELSE
         {key: coalesce(u.qualified_name, u.path, u.name), type: type(r),
          name: coalesce(u.display_name, u.name), file: u.file_path}
       END) AS users
"""

_OLD_LINKS = """
UNWIND $keys AS key
MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id,
                    qualified_name: key})-[r]->(c:Contract)
WHERE type(r) IN $links
RETURN key, type(r) AS type, c.qualified_name AS to
"""


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


def _contract_links(node):
    return {
        (link["type"], link["to"])
        for link in node.get("links") or ()
        if link.get("type") in CONTRACT_LINKS
    }


async def contract_changes(service, repo_url, snapshot_id, diff):
    """Contracts the layer changes, and the code on their other side it
    leaves alone.

    A contract counts as changed when the layer changes or deletes the
    Contract node itself, or when a node the layer touches gains or loses a
    link to it (a handler deleted, a client pointed elsewhere). Every other
    user of that contract in the shared graph must then be in the layer
    (changed, added or deleted) or cleared by it; the rest are listed as
    ``unplanned``. Returns ``[{contract, kind, name, why, users, unplanned}]``.
    """
    nodes = {n["key"]: n for n in diff.get("nodes") or ()}
    why = {}
    for key, n in nodes.items():
        if "Contract" in (n.get("labels") or ()) and n.get("role") != "added":
            why.setdefault(key, set()).add(
                "deleted" if n.get("role") == "deleted" else "changed"
            )
    old = {}
    for row in await _read(
        service,
        _OLD_LINKS,
        keys=sorted(k for k, n in nodes.items() if n.get("role") != "added"),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        links=list(CONTRACT_LINKS),
    ):
        old.setdefault(row["key"], set()).add((row["type"], row["to"]))
    for key, n in nodes.items():
        before = old.get(key, set())
        after = set() if n.get("role") == "deleted" else _contract_links(n)
        for kind, contract in before - after:
            why.setdefault(contract, set()).add(f"{key} stops {kind}")
        for kind, contract in after - before:
            why.setdefault(contract, set()).add(f"{key} starts {kind}")
    if not why:
        return []
    covered = set(nodes) | cleared(diff)
    out = []
    for row in await _read(
        service,
        _CONTRACT_SIDES,
        keys=sorted(why),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        links=list(CONTRACT_LINKS),
    ):
        users = [u for u in row["users"] if u]
        out.append(
            {
                "contract": row["key"],
                "kind": row["kind"],
                "name": row["name"],
                "why": sorted(why[row["key"]]),
                "users": users,
                "unplanned": [u for u in users if u["key"] not in covered],
            }
        )
    return out


def mark_breaks(breaks, diff):
    """Tool-found breaks (``contract_checks``) covered by the layer: a break
    is covered when the layer touches or clears any node that can cover it
    (``covering``/``carrying`` from ``in_graph``, given as keys)."""
    covered = touched(diff) | cleared(diff)
    for b in breaks:
        by = sorted(
            set(b.get("covering_keys") or ()) & covered
            | set(b.get("carrying_keys") or ()) & covered
        )
        b["planned"] = bool(by)
        b["planned_by"] = by
    return breaks


# ---------------------------------------------------------------- rules


def proposed_links(diff):
    """Links the layer would add: each changed or added node's outgoing
    links (its full list, as the layer stores it), with where added code
    lives so new code is judged by its place."""
    out = []
    for n in diff.get("nodes") or ():
        if n.get("role") == "deleted":
            continue
        for link in n.get("links") or ():
            out.append(
                {
                    "from": n["key"],
                    "to": link["to"],
                    "type": link.get("type"),
                    "from_path": n.get("file") if n.get("role") == "added" else None,
                    "step": n["key"],
                }
            )
    return out


async def rule_breaks(service, repo_url, snapshot_id, diff, rules=None):
    """``arch_rules.check_links`` on the layer's links, minus links the
    layer cleared with a reason."""
    links = proposed_links(diff)
    allowed = cleared(diff)
    found = await arch_rules.check_links(service, repo_url, snapshot_id, links, rules)
    return [v for v in found if v.get("step") not in allowed]
