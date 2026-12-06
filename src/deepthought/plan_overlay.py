"""Proposed code on a plan's branch: the plan overlay.

A plan says what the code should become, at any level and for any kind of
change, with five general moves: **add** a node, **remove** a node, **modify**
a node (its name, its location, its signature or its behaviour), and **link**
or **unlink** two nodes. The intent stays free text. ``rename``, ``move``,
``change_signature``, ``change_behaviour``, ``deprecate`` and ``replace``
(remove one node, add or reuse another in its place) are shorthands for
those moves.

The overlay never edits the extracted code graph. It is kept as
``PlanChange`` nodes on the plan's branch, linked to the code nodes they
change (``CHANGES``) and to the nodes a proposed link points at
(``PROPOSES_LINK``). Impact comes from the code graph: a removed or modified
node forces or flags its users through the plan session walk, and the
overlay's own checks flag what only the overlay can show (a new link to a
node the plan removes, a link to remove that the code does not have, a new
node whose name is already taken there).

After the change is made and the code is indexed again, ``conform`` compares
the new snapshot with the overlay, the merge gate: each proposed change is
done or missing, and declarations the code gained or lost that the plan did
not propose are listed as unplanned.

Nothing here depends on a language, framework, codebase or kind of change:
nodes are whatever the graph holds (declarations, files, contracts,
components, tables, configuration keys) and links are its edges.
"""

from __future__ import annotations

from .blast_radius import _seeds
from .plan_check import _is_place

PRIMITIVES = ("add", "remove", "modify", "link", "unlink", "replace")
ASPECTS = {
    "name": "rename",
    "location": "move",
    "signature": "change_signature",
    "behaviour": "change_behaviour",
}
SHORTHANDS = {
    "rename": ("modify", "name"),
    "move": ("modify", "location"),
    "change_signature": ("modify", "signature"),
    "change_behaviour": ("modify", "behaviour"),
    "deprecate": ("modify", "behaviour"),
}
# What a modification does to the users of the node.
BREAKING_ASPECTS = ("name", "location", "signature")


def normal(change):
    """One change in the general form: ``op`` is a move, ``aspect`` says what
    a modify changes, ``to`` is the new name or location (or a link's
    target), ``name`` is what added code is called, ``links`` are the links
    new or changed code makes, each ``{"type", "to"}``."""
    c = {k: v for k, v in dict(change).items() if v not in (None, "", [])}
    op = c.get("op")
    if op in SHORTHANDS:
        c["op"], c["aspect"] = SHORTHANDS[op]
    elif op not in PRIMITIVES:
        raise ValueError(
            "op is add, remove, modify, link or unlink (rename, move, "
            "change_signature, change_behaviour, deprecate and replace are "
            "shorthands)"
        )
    if "replacement" in c and "to" not in c:
        c["to"] = c["replacement"]
    c.pop("replacement", None)
    op = c["op"]
    if op == "modify":
        c.setdefault("aspect", "behaviour")
        if c["aspect"] not in ASPECTS:
            raise ValueError(
                "a modify changes the name, location, signature or behaviour"
            )
        if c["aspect"] in ("name", "location") and not c.get("to"):
            raise ValueError(f"a {c['aspect']} change needs to: the new {c['aspect']}")
    if op == "add" and not c.get("name"):
        raise ValueError("add needs name: what the new code is called")
    if op in ("link", "unlink") and not c.get("to"):
        raise ValueError(f"{op} needs target (from) and to")
    if op != "add" and not c.get("target"):
        raise ValueError(f"{op} needs target")
    links = []
    for link in c.get("links") or ():
        if isinstance(link, dict):
            if link.get("to"):
                links.append({"type": link.get("type"), "to": link["to"]})
            continue
        head, _, rest = str(link).strip().partition(" ")
        if rest and head.replace("_", "").isalpha():
            links.append({"type": head.upper(), "to": rest.strip()})
        else:
            links.append({"type": None, "to": str(link).strip()})
    if op in ("link", "unlink"):
        links = [{"type": (c.get("kind") or "").upper() or None, "to": c["to"]}]
    if links:
        c["links"] = links
    else:
        c.pop("links", None)
    return c


def proposed_names(steps):
    """Names the plan adds, so later changes can link to them."""
    names = set()
    for c in steps:
        if c.get("op") == "add":
            names.add(c["name"])
        if c.get("op") == "replace" and c.get("to") and c.get("to_is_new"):
            names.add(c["to"])
    return names


def session_edit(c, proposed):
    """The plan-session edit whose walk gives the change's impact, or None
    when only the overlay holds it (a link from code that does not exist
    yet, or new code with no place in the code yet)."""
    op, target = c["op"], c.get("target")
    edit = {"id": c["id"]}
    if c.get("note"):
        edit["note"] = c["note"]
    if c.get("parts") and op in ("remove", "modify"):
        edit["parts"] = c["parts"]
    if op == "add":
        if not target:
            return None
        return {**edit, "op": "add", "target": target}
    if op == "remove":
        return {**edit, "op": "remove", "target": target}
    if op == "replace":
        return {
            **edit,
            "op": "replace",
            "target": target,
            **({"replacement": c["to"]} if c.get("to") else {}),
        }
    if op == "modify":
        # The session walk needs only what changes; the new name or place
        # is the overlay's.
        return {**edit, "op": ASPECTS[c["aspect"]], "target": target}
    # link / unlink: the code the link leaves changes behaviour.
    if target in proposed:
        return None
    return {**edit, "op": "change_behaviour", "target": target}


# --------------------------------------------------------------- the graph


def _short(node):
    return {
        "qualified_name": node.get("qualified_name"),
        "name": node.get("name"),
        "file": node.get("file"),
        "line": node.get("start_line"),
    }


async def lookup(service, spec, repo_url, snapshot_id, timeout=30):
    """The node a name, qualified name, file, contract or ``file:line``
    names in the snapshot (with its member ids), or ``(None, [])``."""
    try:
        if _is_place(spec):
            spec = await service._anchor(spec, repo_url, snapshot_id, timeout)
        async with service.driver.session(
            database=service.database,
            default_access_mode="READ",
            notifications_min_severity="OFF",
        ) as session:
            tx = await session.begin_transaction(timeout=timeout)
            try:
                root, seeds = await _seeds(tx, spec, repo_url, snapshot_id)
            finally:
                await tx.rollback()
    except (ValueError, LookupError):
        return None, []
    return _short(root), sorted(seeds)


_HAS_LINK = """
MATCH (a)-[r]->(b)
WHERE elementId(a) IN $a AND elementId(b) IN $b
  AND ($type IS NULL OR type(r) = $type)
RETURN count(r) AS n
"""


async def has_link(service, a_ids, b_ids, link_type):
    if not a_ids or not b_ids:
        return False
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(_HAS_LINK, a=a_ids, b=b_ids, type=link_type)
        rows = await result.data()
    return bool(rows and rows[0]["n"])


async def annotate(service, c, earlier, repo_url, snapshot_id):
    """Resolve what a change names, once, when it is added: each link's
    target (code, or a name the plan adds), whether a link to remove exists,
    and whether an added name is taken already."""
    proposed = proposed_names(earlier)
    if c["op"] == "replace" and c.get("to"):
        found, _ = await lookup(service, c["to"], repo_url, snapshot_id)
        c["to_is_new"] = found is None
    if c["op"] == "add":
        found, _ = await lookup(service, c["name"], repo_url, snapshot_id)
        if found and found.get("file"):
            c["name_taken_in"] = found["file"]
    links = []
    from_ids = []
    if c.get("target") and c["target"] not in proposed:
        _, from_ids = await lookup(service, c["target"], repo_url, snapshot_id)
    for link in c.get("links") or ():
        out = dict(link)
        if link["to"] in proposed or (c["op"] == "add" and link["to"] == c["name"]):
            out["resolved"] = "proposed"
        else:
            node, ids = await lookup(service, link["to"], repo_url, snapshot_id)
            out["resolved"] = node
            if c["op"] in ("link", "unlink") and node and from_ids:
                out["exists"] = await has_link(service, from_ids, ids, link["type"])
        links.append(out)
    if links:
        c["links"] = links
    return c


# --------------------------------------------------------------- the overlay


def entries(steps, edits):
    """One overlay entry per change, with the code node it is about (the
    plan session's resolved root) when it has one."""
    out = []
    for c in steps:
        state = edits.get(c["id"])
        root = (state or {}).get("root") or {}
        entry = {
            "step": c["id"],
            "op": c["op"],
            "aspect": c.get("aspect"),
            "target": c.get("target"),
            "node": {
                "name": root.get("name"),
                "qualified_name": root.get("qualified_name"),
                "file": root.get("file"),
                "line": root.get("start_line"),
            }
            if root
            else None,
            "name": c.get("name"),
            "to": c.get("to"),
            "links": c.get("links") or [],
        }
        for key in ("to_is_new", "name_taken_in", "note"):
            if c.get(key) is not None:
                entry[key] = c[key]
        out.append(entry)
    return out


def _label(entry):
    node = entry.get("node")
    if node and node.get("file"):
        where = node["file"] + (f":{node['line']}" if node.get("line") else "")
        return f"{where} {node.get('name') or ''}".strip()
    return entry.get("target") or entry.get("name") or "?"


def _key(entry):
    node = entry.get("node") or {}
    return node.get("qualified_name") or entry.get("target")


def conflicts(items):
    """What the overlay contradicts in itself or in the code."""
    removed, breaking = {}, {}
    for e in items:
        if e["op"] in ("remove", "replace") and _key(e):
            removed[_key(e)] = e["step"]
        if e["op"] == "modify" and e["aspect"] in BREAKING_ASPECTS and _key(e):
            breaking[_key(e)] = e
    out = []
    for e in items:
        for link in e["links"]:
            to = link.get("resolved")
            if e["op"] == "unlink":
                if link.get("exists") is False:
                    out.append(
                        f"step {e['step']}: {_label(e)} has no "
                        f"{link['type'] or ''} link to {link['to']} in the code".replace(
                            "  ", " "
                        )
                    )
                continue
            if to is None:
                out.append(
                    f"step {e['step']}: link to {link['to']}, which is neither in "
                    "the code nor added by the plan"
                )
                continue
            if not isinstance(to, dict):
                continue
            qn = to.get("qualified_name")
            if qn in removed:
                out.append(
                    f"step {e['step']}: new link to {link['to']}, which step "
                    f"{removed[qn]} removes"
                )
            elif qn in breaking:
                b = breaking[qn]
                out.append(
                    f"step {e['step']}: new link to {link['to']}, whose "
                    f"{b['aspect']} step {b['step']} changes"
                    + (f" (to {b['to']})" if b.get("to") else "")
                    + ": write it against the new one"
                )
        if e["op"] == "add" and e.get("name_taken_in"):
            out.append(
                f"step {e['step']}: adds {e['name']}, a name the code already "
                f"has in {e['name_taken_in']}"
            )
    return out


def proposed_links(items):
    """The links the overlay adds, as ``{from, to, type}`` with qualified
    names where the code has them (a name the plan adds otherwise), for
    checks such as architecture rules."""
    out = []
    for e in items:
        if e["op"] == "unlink":
            continue
        node = e.get("node") or {}
        source = (
            e["name"]
            if e["op"] == "add"
            else node.get("qualified_name") or e.get("target")
        )
        for link in e["links"]:
            to = link.get("resolved")
            out.append(
                {
                    "from": source,
                    "to": to.get("qualified_name")
                    if isinstance(to, dict)
                    else link["to"],
                    "type": link.get("type"),
                    "step": e["step"],
                }
            )
    return out


def counts(items):
    tally = {
        "added": 0,
        "removed": 0,
        "modified": 0,
        "links added": 0,
        "links removed": 0,
    }
    for e in items:
        if e["op"] == "add":
            tally["added"] += 1
        elif e["op"] == "remove":
            tally["removed"] += 1
        elif e["op"] == "replace":
            tally["removed"] += 1
            tally["added"] += 1 if e.get("to_is_new") else 0
        elif e["op"] == "modify":
            tally["modified"] += 1
        if e["op"] == "unlink":
            tally["links removed"] += len(e["links"])
        elif e["links"]:
            tally["links added"] += len(e["links"])
    if not any(tally.values()):
        return ""
    return (
        "Proposed code: " + ", ".join(f"{n} {k}" for k, n in tally.items() if n) + "."
    )


def lines(items):
    """The overlay as a reviewer reads it: one line per proposed change."""
    out = []
    for e in items:
        what = {
            "add": f"+ add {e['name']}"
            + (f" (in {_label(e)})" if e.get("node") or e.get("target") else ""),
            "remove": f"- remove {_label(e)}",
            "replace": f"- replace {_label(e)}"
            + (
                f" with {e['to']}{' (new)' if e.get('to_is_new') else ''}"
                if e.get("to")
                else ""
            ),
            "modify": f"~ {e['aspect']} of {_label(e)}"
            + (f" -> {e['to']}" if e.get("to") else ""),
            "link": f"+ link from {_label(e)}",
            "unlink": f"- link from {_label(e)}",
        }[e["op"]]
        if e["links"]:
            what += " " + "; ".join(
                f"{(link.get('type') or 'uses').lower()} {link['to']}"
                for link in e["links"]
            )
        out.append(f"{e['step']}: {what}")
    return out


_CLEAR = """
MATCH (n:PlanChange {plan_id: $plan_id, branch: $branch}) DETACH DELETE n
"""

_WRITE = """
UNWIND $rows AS r
CREATE (c:PlanChange {plan_id: $plan_id, branch: $branch, step_id: r.step,
                      op: r.op, aspect: r.aspect, name: r.name, target: r.target,
                      to: r.to, file: r.file, line: r.line,
                      plan_snapshot: $snapshot})
WITH c, r
OPTIONAL MATCH (s:PlanStep {plan_id: $plan_id, branch: $branch, step_id: r.step})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (s)-[:PROPOSES]->(c))
WITH c, r
OPTIONAL MATCH (n:GraphNode {repo_url: $repo, snapshot_id: $snapshot_code,
                             qualified_name: r.qualified_name})
WHERE r.qualified_name IS NOT NULL
FOREACH (_ IN CASE WHEN n IS NULL THEN [] ELSE [1] END | MERGE (c)-[:CHANGES]->(n))
"""

_WRITE_LINKS = """
UNWIND $rows AS r
MATCH (c:PlanChange {plan_id: $plan_id, branch: $branch, step_id: r.step})
OPTIONAL MATCH (n:GraphNode {repo_url: $repo, snapshot_id: $snapshot_code,
                             qualified_name: r.qualified_name})
WHERE r.qualified_name IS NOT NULL
OPTIONAL MATCH (p:PlanChange {plan_id: $plan_id, branch: $branch, op: 'add',
                              name: r.to})
WITH c, r, coalesce(n, p) AS t
FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END |
  CREATE (c)-[:PROPOSES_LINK {type: r.type, removes: r.removes, to: r.to}]->(t))
"""


async def write(service, plan, items):
    """Write the overlay as ``PlanChange`` nodes beside the plan's steps."""
    params = {
        "plan_id": plan["plan_id"],
        "branch": plan["branch"],
        "snapshot": plan["snapshot_id"],
        "snapshot_code": plan["snapshot_id"],
        "repo": plan["repo_url"],
    }
    rows, links = [], []
    for e in items:
        node = e.get("node") or {}
        rows.append(
            {
                "step": e["step"],
                "op": e["op"],
                "aspect": e.get("aspect"),
                "name": e.get("name"),
                "target": e.get("target"),
                "to": e.get("to"),
                "file": node.get("file"),
                "line": node.get("line"),
                "qualified_name": node.get("qualified_name"),
            }
        )
        for link in e["links"]:
            to = link.get("resolved")
            links.append(
                {
                    "step": e["step"],
                    "type": link.get("type"),
                    "to": link["to"],
                    "removes": e["op"] == "unlink",
                    "qualified_name": to.get("qualified_name")
                    if isinstance(to, dict)
                    else None,
                }
            )
    async with service.driver.session(
        database=service.database, default_access_mode="WRITE"
    ) as session:
        await (await session.run(_CLEAR, params)).consume()
        if rows:
            await (await session.run(_WRITE, {**params, "rows": rows})).consume()
        if links:
            await (await session.run(_WRITE_LINKS, {**params, "rows": links})).consume()


# --------------------------------------------------------------- merge gate


_NODE_PROPS = """
MATCH (n:GraphNode {repo_url: $repo, snapshot_id: $snapshot, qualified_name: $qn})
RETURN properties(n) AS p LIMIT 1
"""

_DECLARED = """
MATCH (d:Symbol {repo_url: $repo, snapshot_id: $snapshot})
WHERE d.source_definition_id IS NULL AND d.qualified_name IS NOT NULL
RETURN DISTINCT d.qualified_name AS qn, d.name AS name, d.file_path AS file
"""

_POSITION = ("snapshot_id", "start_line", "end_line", "start_column", "end_column")


async def _props(service, repo, snapshot, qn):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        rows = await (
            await session.run(_NODE_PROPS, repo=repo, snapshot=snapshot, qn=qn)
        ).data()
    if not rows:
        return None
    return {k: v for k, v in rows[0]["p"].items() if k not in _POSITION}


async def _declared(service, repo, snapshot):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        rows = await (await session.run(_DECLARED, repo=repo, snapshot=snapshot)).data()
    return {r["qn"]: r for r in rows}


def _is_test(path):
    from .plan_session import _is_test as is_test

    return is_test(path or "")


async def conform(service, plan, after_snapshot):
    """Compare the code after the change (``after_snapshot``) with the
    overlay: each proposed change is done or missing, and declarations
    added or removed that the plan did not propose are unplanned."""
    repo, before = plan["repo_url"], plan["snapshot_id"]
    items = plan["overlay"]
    results = []
    explained_added, explained_removed = set(), set()

    async def find(spec):
        node, ids = await lookup(service, spec, repo, after_snapshot)
        return node, ids

    for e in items:
        node = e.get("node") or {}
        qn = node.get("qualified_name")
        status, detail = "done", ""
        if e["op"] == "add":
            found, _ = await find(e["name"])
            if found:
                explained_added.add(found["qualified_name"])
                detail = f"{found.get('file')}:{found.get('line')}"
            else:
                status, detail = "missing", f"{e['name']} is not in the code"
        elif e["op"] in ("remove", "replace"):
            still = await _props(service, repo, after_snapshot, qn) if qn else None
            if qn:
                explained_removed.add(qn)
            if still is not None:
                status, detail = "missing", f"{_label(e)} is still in the code"
            if e["op"] == "replace" and e.get("to"):
                found, _ = await find(e["to"])
                if found:
                    explained_added.add(found["qualified_name"])
                else:
                    status, detail = "missing", f"{e['to']} is not in the code"
        elif e["op"] == "modify":
            if e["aspect"] in ("name", "location"):
                found, _ = await find(e["to"]) if e["aspect"] == "name" else (None, [])
                if e["aspect"] == "location":
                    found, _ = await find(node.get("name") or e["target"])
                    ok = bool(found) and (
                        e["to"] in (found.get("file") or "")
                        or e["to"] in (found.get("qualified_name") or "")
                    )
                else:
                    ok = bool(found)
                old = await _props(service, repo, after_snapshot, qn) if qn else None
                if found:
                    explained_added.add(found["qualified_name"])
                if qn:
                    explained_removed.add(qn)
                if not ok or (e["aspect"] == "name" and old is not None):
                    status = "missing"
                    detail = f"{_label(e)} not {e['aspect']}d to {e['to']}".replace(
                        "named", "renamed"
                    ).replace("locationd", "moved")
            else:
                a = await _props(service, repo, before, qn) if qn else None
                b = await _props(service, repo, after_snapshot, qn) if qn else None
                if b is None:
                    status, detail = "missing", f"{_label(e)} is gone, not modified"
                elif a == b:
                    status, detail = (
                        "unchanged",
                        f"{_label(e)}: the graph shows no change to it "
                        "(a change inside its body may not show)",
                    )
        else:
            src = e.get("target")
            for link in e["links"]:
                _, a_ids = await find(src)
                _, b_ids = await find(link["to"])
                exists = await has_link(service, a_ids, b_ids, link.get("type"))
                if exists == (e["op"] == "unlink"):
                    status = "missing"
                    detail = f"link {src} -> {link['to']} " + (
                        "still there" if e["op"] == "unlink" else "not in the code"
                    )
        results.append(
            {
                "step": e["step"],
                "change": lines([e])[0],
                "status": status,
                "detail": detail,
            }
        )
    old = await _declared(service, repo, before)
    new = await _declared(service, repo, after_snapshot)
    gained = [
        new[q]
        for q in sorted(set(new) - set(old) - explained_added)
        if not _is_test(new[q]["file"])
    ]
    lost = [
        old[q]
        for q in sorted(set(old) - set(new) - explained_removed)
        if not _is_test(old[q]["file"])
    ]

    def by_file(rows):
        files = {}
        for r in rows:
            files.setdefault(r["file"] or "?", []).append(r["name"] or r["qn"])
        return [f"{f}: {', '.join(sorted(n))}" for f, n in sorted(files.items())]

    done = sum(1 for r in results if r["status"] == "done")
    return {
        "plan": plan["plan_id"],
        "before": before,
        "after": after_snapshot,
        "summary": (
            f"{done} of {len(results)} proposed change(s) done; "
            f"{len(gained)} declaration(s) added and {len(lost)} removed that the "
            "plan did not propose (tests left out)."
        ),
        "changes": results,
        "unplanned_added": by_file(gained),
        "unplanned_removed": by_file(lost),
    }
