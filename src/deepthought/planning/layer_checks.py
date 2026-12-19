"""Checks a layer gets: decisions that went stale, contracts it changes
without changing their other side, and architecture rules its new links
break.

Every check reads what ``layers.layer_diff`` returns: the nodes the layer
adds, changes or deletes (``role``), the links it adds or deletes, and
its decisions with the fingerprints their code had when they were set.

Nothing here depends on a language, framework or repository: decisions use
the code fingerprint every declaration carries, contracts are the graph's
Contract nodes and the HANDLES/REQUESTS/PUBLISHES/CONSUMES links every
service reader writes, and rules are the repository's own rule file.
"""

from __future__ import annotations

from . import arch_rules, layers

# Code -> contract links: one side serves the contract, the other uses it.
CONTRACT_LINKS = ("HANDLES", "REQUESTS", "PUBLISHES", "CONSUMES")


def _touched(diff):
    return {n["key"] for n in diff.get("nodes") or ()}


async def check_layer(service, layer_id, *, rules=None):
    """All three checks on one layer:
    ``{stale_decisions, contract_changes, rule_breaks}``."""
    diff = await layers.layer_diff(service, layer_id)
    return {
        "stale_decisions": await stale_decisions(service, layer_id, diff),
        "contract_changes": await contract_changes(service, layer_id, diff),
        "rule_breaks": await rule_breaks(service, layer_id, diff, rules=rules),
    }


# ---------------------------------------------------------------- decisions


def stale_reasons(decision, now):
    """Why a decision no longer holds. ``now`` maps each ``about`` key to the
    code's properties in the checkout, or ``None`` where no code has that
    key any more. A target whose fingerprint was recorded is stale when its
    fingerprint differs; one recorded without (code the layer adds) only
    once it is gone."""
    recorded = decision.get("fingerprints") or {}
    out = []
    for key in sorted(set(decision.get("about") or ())):
        node = now.get(key)
        if node is None:
            out.append(f"{key}: no longer in the code")
        elif recorded.get(key) and node.get("fingerprint") != recorded[key]:
            out.append(f"{key}: code changed since the decision")
    return out


async def stale_decisions(service, layer_id, diff=None):
    """Open decisions in the layer whose code is gone or changed since they
    were set, read through the layer's checkout: ``[{id, title, reasons}]``."""
    diff = diff or await layers.layer_diff(service, layer_id)
    decisions = [
        d
        for d in diff.get("decisions") or ()
        if d.get("status") not in ("superseded", "rejected")
    ]
    keys = sorted({k for d in decisions for k in d.get("about") or ()})
    now = await layers.resolve(service, layer_id, keys) if keys else {}
    out = []
    for d in decisions:
        reasons = stale_reasons(d, now)
        if reasons:
            out.append({"id": d.get("id"), "title": d.get("title"), "reasons": reasons})
    return out


def follow(lost, recorded, candidates):
    """Where code a decision was about went: ``lost`` is the key no longer
    found, ``recorded`` its fingerprint at decision time, ``candidates``
    ``{key: fingerprint}`` of declarations that are new in the checkout.
    The unique new declaration with the same fingerprint, else ``None``
    (twins are ambiguous, and edited code is not followed)."""
    if not recorded:
        return None
    hits = [k for k, fp in candidates.items() if fp == recorded and k != lost]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- contracts

# Users of contracts in what the layer sits on, so a contract the layer
# deletes still shows who used it.
_USERS = """
MATCH (c:Contract {repo_url: $repo_url})
WHERE c.qualified_name IN $keys
OPTIONAL MATCH (u)-[r]->(c)
WHERE type(r) IN $links
RETURN c.qualified_name AS key, coalesce(c.contract_kind, 'Contract') AS kind,
       c.name AS name,
       collect(DISTINCT CASE WHEN u IS NULL THEN NULL ELSE
         {key: coalesce(u.qualified_name, u.path, u.name), type: type(r),
          name: coalesce(u.display_name, u.name), file: u.file_path,
          line: u.start_line}
       END) AS users
"""

_USERS_IN_SNAPSHOT = """
MATCH (c:Contract {repo_url: $repo_url, snapshot_id: $snapshot})
WHERE c.qualified_name IN $keys
OPTIONAL MATCH (u)-[r]->(c)
WHERE u.snapshot_id = $snapshot AND type(r) IN $links
RETURN c.qualified_name AS key, coalesce(c.contract_kind, 'Contract') AS kind,
       c.name AS name,
       collect(DISTINCT CASE WHEN u IS NULL THEN NULL ELSE
         {key: coalesce(u.qualified_name, u.path, u.name), type: type(r),
          name: coalesce(u.display_name, u.name), file: u.file_path,
          line: u.start_line}
       END) AS users
"""


async def _contract_users(service, info, **params):
    """Contracts and their users as seen by what the layer sits on: the
    parent layer's checkout, or the base snapshot."""
    if info["on"] != info["base"]:
        return await layers.query(service, info["on"], _USERS, params)
    return await layers._run(
        service, _USERS_IN_SNAPSHOT, snapshot=info["base"], **params
    )


async def contract_changes(service, layer_id, diff=None):
    """Contracts the layer changes, and the code on their other side it
    leaves alone.

    A contract counts as changed when the layer changes or deletes the
    Contract node itself, or adds or deletes a HANDLES/REQUESTS/PUBLISHES/
    CONSUMES link to it (a handler removed, a client pointed elsewhere).
    Every user of that contract must then be in the layer or cleared by it;
    the rest are ``unplanned``.
    Returns ``[{contract, kind, name, why, users, unplanned}]``.
    """
    diff = diff or await layers.layer_diff(service, layer_id)
    why = {}
    for n in diff.get("nodes") or ():
        if "Contract" in (n.get("labels") or ()) and n.get("role") != "added":
            why.setdefault(n["key"], set()).add(n["role"])
    for link in diff.get("links") or ():
        if link["type"] in CONTRACT_LINKS and link.get("to_key"):
            verb = "starts" if link["role"] == "added" else "stops"
            why.setdefault(link["to_key"], set()).add(
                f"{link['from_key']} {verb} {link['type']}"
            )
    if not why:
        return []
    info = await layers.layer(service, layer_id)
    covered = _touched(diff)
    rows = await _contract_users(
        service,
        info,
        repo_url=info["repo_url"],
        keys=sorted(why),
        links=list(CONTRACT_LINKS),
    )
    out = []
    for row in rows:
        users = sorted((u for u in row["users"] if u), key=lambda u: u["key"])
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
    return sorted(out, key=lambda c: c["contract"])


# ---------------------------------------------------------------- rules


def proposed_links(diff):
    """Links the layer adds, with where added code lives so new code is
    judged by its place."""
    added = {
        n["key"]: n.get("file") for n in diff.get("nodes") or () if n["role"] == "added"
    }
    return [
        {
            "from": link["from_key"],
            "to": link["to_key"],
            "type": link["type"],
            "from_path": added.get(link["from_key"]),
            "step": link["from_key"],
        }
        for link in diff.get("links") or ()
        if link["role"] == "added" and link.get("to_key")
    ]


async def rule_breaks(service, layer_id, diff=None, *, rules=None):
    """``arch_rules.check_links`` on the links the layer adds."""
    diff = diff or await layers.layer_diff(service, layer_id)
    info = await layers.layer(service, layer_id)
    found = await arch_rules.check_links(
        service, info["repo_url"], info["base"], proposed_links(diff), rules
    )
    return found


async def flow_changes(service, layer_id, **options):
    """What the layer does to the system's flows: each flow it reaches,
    marked proven, blind, look here, added or removed
    (``query.shape.compare``), read from the layer's checkout and the
    snapshot it sits on, and the marks rolled up to functions, parts,
    areas, contracts, data and the system (``levels``,
    ``query.shape.levels``)."""
    from ..query.shape.compare import flow_changes as compare_flows
    from ..query.shape.levels import read_levels
    from ..query.shape.walk import overlay_reader, snapshot_reader

    info = await layers.layer(service, layer_id)
    params = await layers.visibility(service, layer_id)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction()
        try:
            base_read = snapshot_reader(tx, info["repo_url"], info["base"])
            # What the layer leaves alone reads as the snapshot does, and
            # was read with the snapshot's own flows.
            plan_read = await overlay_reader(tx, params, base_read)
            found = await compare_flows(
                base_read,
                plan_read,
                params["__dt_touched"],
                params["__dt_visible"],
                **options,
            )
            found["levels"] = await read_levels(plan_read, found)
        finally:
            await tx.rollback()
    return {"layer": layer_id, "snapshot": info["base"], **found}


async def flow_check(service, layer_id, written_snapshot, **options):
    """The plan layer checked against the code written for it, flow by
    flow (``query.shape.versus``): each flow the plan or the code changes
    is done, differs, missing, unplanned or left, rolled up to functions,
    parts, areas, contracts, data and the system (``levels``).
    ``written_snapshot``: the snapshot indexed from the written code, of the
    same repository as the snapshot the layer sits on."""
    from ..query.shape.levels import read_levels
    from ..query.shape.versus import VERDICTS, versus, written_changes
    from ..query.shape.walk import snapshot_reader

    info = await layers.layer(service, layer_id)
    planned = await flow_changes(service, layer_id, **options)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction()
        try:
            head = snapshot_reader(tx, info["repo_url"], written_snapshot)
            written = await written_changes(
                snapshot_reader(tx, info["repo_url"], info["base"]), head, **options
            )
            found = versus(planned, written)
            found["levels"] = await read_levels(head, found, VERDICTS)
        finally:
            await tx.rollback()
    return {
        "layer": layer_id,
        "snapshot": info["base"],
        "written": written_snapshot,
        **found,
    }
