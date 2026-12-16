"""A plan kept in the graph as a layer.

Each plan branch is one ``Layer`` (``layers``): the draft is the plan's id
and what a person merged is ``<plan id>@main``. The layer node keeps the
plan's history (``log``: one JSON commit per entry, oldest first) and the
layer's code is what the plan proposes:

* a step's code node, and every reached place decided ``change`` or
  ``covered`` (or that a step covers by itself), is a changed copy with
  ``plan_verdict``, ``plan_steps`` and ``reason``;
* what a step removes is a tombstone, what it adds is a new node, and the
  links it adds or removes are the copy's own links;
* a place decided ``not_affected`` is a ``CLEARS`` link with the reason;
* each decision document is a ``Decision`` with its markdown, ``ABOUT`` the
  code it names.

The layer's code is derived from the log, so it is written again whenever
an edit takes something back; edits that only add are applied on top.
"""

from __future__ import annotations

import json

from . import layers as lay

MAIN = "@main"


def layer_id(plan_id, branch="draft"):
    return plan_id if branch == "draft" else plan_id + MAIN


async def _run(service, query, **params):
    return await lay._run(service, query, **params)


# ------------------------------------------------------------------ history


async def ensure(service, plan_id, branch, title, repo_url, snapshot_id, author):
    """The branch's layer, opened on ``snapshot_id`` when it is new."""
    lid = layer_id(plan_id, branch)
    rows = await _run(
        service, "MATCH (l:Layer {layer_id:$id}) RETURN l.base AS base", id=lid
    )
    if not rows:
        await lay.create_layer(
            service, repo_url, snapshot_id, title, author, notes=title, layer_id=lid
        )
        await _run(
            service,
            "MATCH (l:Layer {layer_id:$id}) SET l.plan_id = $plan, l.branch = $branch,"
            " l.log = [], l.created_at = datetime()",
            id=lid,
            plan=plan_id,
            branch=branch,
        )
    return lid


async def append(service, lid, commit):
    """Add one commit to the layer's history."""
    await _run(
        service,
        "MATCH (l:Layer {layer_id:$id})"
        " SET l.log = coalesce(l.log, []) + $entry, l.head = $head,"
        " l.head_seq = $seq",
        id=lid,
        entry=json.dumps(commit, default=str),
        head=commit["commit_id"],
        seq=commit["seq"],
    )


async def read(service, plan_id, branch="draft"):
    """``(head, commits)``: the layer's facts and its history, or ``(None, [])``."""
    rows = await _run(
        service,
        "MATCH (l:Layer {layer_id:$id}) RETURN l.name AS title, l.repo_url AS repo,"
        " l.base AS snapshot, l.head AS head, l.log AS log",
        id=layer_id(plan_id, branch),
    )
    if not rows:
        return None, []
    head = rows[0]
    commits = [json.loads(x) for x in head.pop("log") or ()]
    return head, commits


async def merge(service, plan_id, person, at):
    """``main`` takes the draft's history; returns the head merged."""
    draft, commits = await read(service, plan_id, "draft")
    if draft is None or not commits:
        return None
    main = await ensure(
        service,
        plan_id,
        "main",
        draft["title"],
        draft["repo"],
        commits[-1].get("snapshot") or draft["snapshot"],
        person,
    )
    await _run(
        service,
        "MATCH (l:Layer {layer_id:$id}) SET l.log = $log, l.head = $head,"
        " l.head_seq = $seq, l.merged_by = $person, l.merged_at = $at",
        id=main,
        log=[json.dumps(c, default=str) for c in commits],
        head=commits[-1]["commit_id"],
        seq=commits[-1]["seq"],
        person=person,
        at=at,
    )
    return commits[-1]["commit_id"]


async def plans(service, repo_url):
    """Every plan of the repository: ``{plan_id, title, snapshot, created_at,
    branches: [{branch, head, seq}]}``."""
    return await _run(
        service,
        "MATCH (l:Layer {repo_url:$repo}) WHERE l.plan_id IS NOT NULL"
        " WITH l.plan_id AS plan_id, collect(l) AS ls"
        " WITH plan_id, [x IN ls WHERE x.branch = 'draft'][0] AS d, ls"
        " RETURN plan_id, coalesce(d, ls[0]).name AS title,"
        " coalesce(d, ls[0]).base AS snapshot,"
        " toString(coalesce(d, ls[0]).created_at) AS created_at,"
        " [x IN ls | {branch: x.branch, head: x.head, seq: x.head_seq}] AS branches"
        " ORDER BY created_at DESC, plan_id",
        repo=repo_url,
    )


# --------------------------------------------------------------- the code


def _merge_op(ops, key, op, props=None, reason=None, links=None):
    have = ops.get(key)
    if have is None:
        have = ops[key] = {"op": op, "key": key, "props": {}, "reasons": []}
    if op == "delete" or (op == "add" and have["op"] != "delete"):
        have["op"] = op
    have["props"].update(props or {})
    if reason and reason not in have["reasons"]:
        have["reasons"].append(reason)
    if links:
        have.setdefault("links", []).extend(links)
    return have


async def _keys(service, plan, ids):
    """``{elementId: qualified_name}`` for snapshot nodes, cached per plan."""
    cache = plan.setdefault("_layer_keys", {})
    missing = [i for i in ids if i and i not in cache]
    if missing:
        rows = await _run(
            service,
            "MATCH (n) WHERE elementId(n) IN $ids"
            " RETURN elementId(n) AS id, n.qualified_name AS key",
            ids=missing,
        )
        for r in rows:
            cache[r["id"]] = r["key"]
        for i in missing:
            cache.setdefault(i, None)
    return {i: cache.get(i) for i in ids if i}


def _added_key(plan, name):
    return f"{plan['repo_url']}::plan::{name}"


async def desired(plan, reached, decided, overlay):
    """What the layer should hold: ``(ops by key, links, clears by key)``."""
    service = plan["service"]
    ops, links, clears = {}, [], {}
    ids = [r["node"] for r in reached.values() if r.get("node")]
    keys = await _keys(service, plan, ids)
    added = {
        e["name"]: _added_key(plan, e["name"])
        for e in overlay
        if e["op"] == "add" and e.get("name")
    }
    for e in overlay:
        node = e.get("node") or {}
        key = node.get("qualified_name")
        change = " ".join(
            str(x) for x in (e["op"], e.get("aspect"), e.get("to")) if x
        ).strip()
        reason = f"step {e['step']}: {e.get('note') or change}"
        if e["op"] == "add" and e.get("name"):
            key = added[e["name"]]
            _merge_op(
                ops,
                key,
                "add",
                {
                    "name": e["name"],
                    "file_path": node.get("file") or e.get("target"),
                    "plan_steps": e["step"],
                },
                reason,
            )
        elif not key:
            continue
        elif e["op"] == "remove":
            _merge_op(ops, key, "delete", {"plan_steps": e["step"]}, reason)
        else:
            _merge_op(
                ops,
                key,
                "change",
                {"plan_change": change, "plan_steps": e["step"]},
                reason,
            )
        for link in e.get("links") or ():
            to = link.get("resolved")
            target = (to or {}).get("qualified_name") if isinstance(to, dict) else None
            target = target or added.get(link.get("to"))
            if target and link.get("type"):
                links.append(
                    {
                        "op": "unlink" if e["op"] == "unlink" else "link",
                        "key": key,
                        "type": link["type"],
                        "to": target,
                        "reason": reason,
                    }
                )
    for anchor, row in reached.items():
        key = keys.get(row.get("node"))
        if not key:
            continue
        d = decided.get(anchor)
        verdict = (
            d["verdict"]
            if d
            else {"step": "change", "covered": "covered"}.get(row["auto"] or "")
        )
        reason = (d or {}).get("reason") or (
            "planned" if row["auto"] == "step" else "a step covers it"
        )
        if verdict == "not_affected":
            clears[key] = reason
        elif verdict in ("change", "covered") and (
            key not in ops or ops[key]["op"] == "change"
        ):
            _merge_op(
                ops,
                key,
                "change",
                {
                    "plan_verdict": verdict,
                    "plan_steps": ",".join(sorted(row["steps"])),
                },
                reason,
            )
    return ops, links, clears


def _op(item):
    op = {"op": item["op"], "key": item["key"], "reason": "; ".join(item["reasons"])}
    if item["op"] in ("change", "add"):
        op["props"] = item["props"]
    if item["op"] == "add":
        op["labels"] = ["Symbol"]
    return op


async def _drop_code(service, lid, repo):
    await _run(
        service,
        "MATCH (n:GraphNode {repo_url:$repo, snapshot_id:$snap}) DETACH DELETE n",
        repo=repo,
        snap=lay._snap(lid),
    )
    await _run(
        service,
        "MATCH (s)-[r]->() WHERE r.layer_id = $id DELETE r",
        id=lid,
    )


async def _rebase(plan, lid, info=None):
    """Re-read on a newer snapshot: the layer moves onto it."""
    info = info or await lay.layer(plan["service"], lid)
    if info["base"] == plan["snapshot_id"]:
        return
    await _run(
        plan["service"],
        "MATCH (l:Layer {layer_id:$id}) OPTIONAL MATCH (l)-[o:ON]->() DELETE o"
        " WITH DISTINCT l SET l.base = $snap, l.on = $snap"
        " WITH l MATCH (s:AnalysisSnapshot {repo_url:$repo, snapshot_id:$snap})"
        " CREATE (l)-[:ON]->(s)",
        id=lid,
        snap=plan["snapshot_id"],
        repo=plan["repo_url"],
    )
    # Its code was copied from the old snapshot: written again from the log.
    await _drop_code(plan["service"], lid, plan["repo_url"])
    plan.pop("_layer_state", None)


async def sync(plan, reached, decided, overlay):
    """Write the plan's proposed code as its branch's layer."""
    service = plan["service"]
    lid = layer_id(plan["plan_id"], plan["branch"])
    info = await lay.layer(service, lid)
    ops, links, clears = await desired(plan, reached, decided, overlay)
    want = {
        k: (v["op"], json.dumps(v["props"], sort_keys=True)) for k, v in ops.items()
    }
    link_ids = [json.dumps(x, sort_keys=True) for x in links]
    last = plan.get("_layer_state")
    rebuild = (
        last is None
        or last["base"] != plan["snapshot_id"]
        or any(want.get(k, (None,))[0] != v[0] for k, v in last["ops"].items())
        # A proposed declaration already written can't be created again:
        # new props for it (another step adds it too) rewrite the layer.
        or any(v[0] == "add" and want.get(k) != v for k, v in last["ops"].items())
        or not set(last["links"]) <= set(link_ids)
    )
    await _rebase(plan, lid, info)
    if rebuild:
        await _drop_code(service, lid, plan["repo_url"])
        todo = [_op(v) for v in ops.values()]
        new_links = links
    else:
        todo = [_op(v) for k, v in ops.items() if last["ops"].get(k) != want[k]]
        new_links = [x for x, i in zip(links, link_ids) if i not in set(last["links"])]
    # Links to code the plan deletes, or that the layer can't find, are left
    # out rather than failing the plan; checkPlan lists them as conflicts.
    gone = {k for k, v in ops.items() if v["op"] == "delete"}
    new_links = [x for x in new_links if x["to"] not in gone and x["key"] not in gone]
    if todo or new_links:
        found = await lay.resolve(
            service, lid, sorted({x["to"] for x in new_links} - set(ops))
        )
        new_links = [x for x in new_links if x["to"] in ops or found.get(x["to"])]
        await lay.edit_layer(service, lid, todo + new_links)
    await _run(
        service,
        "MATCH (l:Layer {layer_id:$id})-[c:CLEARS]->() WHERE NOT c.key IN $keep"
        " DELETE c",
        id=lid,
        keep=list(clears),
    )
    by_reason = {}
    for key, reason in clears.items():
        by_reason.setdefault(reason, []).append(key)
    for reason, keys in by_reason.items():
        await lay.clear(service, lid, keys, reason)
    plan["_layer_state"] = {
        "base": plan["snapshot_id"],
        "ops": want,
        "links": link_ids,
    }
    return lid


# --------------------------------------------------------------- decisions


def markdown(doc):
    """A decision document as markdown."""
    out = []
    for field, head in (("context", "Context"), ("rationale", "Rationale")):
        if doc.get(field):
            out.append(f"## {head}\n\n{doc[field]}")
    for field, head in (
        ("constraints", "Constraints"),
        ("acceptance", "Acceptance"),
        ("about", "About"),
        ("steps", "Steps"),
    ):
        if doc.get(field):
            out.append(f"## {head}\n\n" + "\n".join(f"- {x}" for x in doc[field]))
    return "\n\n".join(out)


async def write_documents(plan, docs, located, flagged):
    """Each document in force as a ``Decision`` of the branch's layer,
    ``ABOUT`` the code its anchors name."""
    service = plan["service"]
    lid = layer_id(plan["plan_id"], plan["branch"])
    await _rebase(plan, lid)
    await _run(
        service,
        "MATCH (d:Decision {layer_id:$id}) WHERE NOT d.decision_id IN $keep"
        " DETACH DELETE d",
        id=lid,
        keep=list(docs),
    )
    for ident, doc in docs.items():
        about = [
            a["about"]
            for a in doc.get("anchors") or ()
            if a.get("status") != "new" and a.get("about")
        ]
        ids = [
            located[k]["id"]
            for k in (_anchor_key(a) for a in doc.get("anchors") or ())
            if a_found(located, k)
        ]
        keys = [k for k in (await _keys(service, plan, ids)).values() if k]
        await lay.set_decision(
            service,
            lid,
            doc.get("title") or ident,
            markdown(doc),
            status=doc.get("status") or "proposed",
            about=keys,
            decision_id=ident,
        )
        await _run(
            service,
            "MATCH (d:Decision {layer_id:$id, decision_id:$doc})"
            " SET d.version = $version, d.commit_id = $commit, d.stale = $stale,"
            " d.stale_reasons = $reasons, d.steps = $steps, d.about_text = $about",
            id=lid,
            doc=ident,
            version=doc.get("version"),
            commit=doc.get("commit_id"),
            stale=ident in flagged,
            reasons=flagged.get(ident) or [],
            steps=doc.get("steps") or [],
            about=about,
        )


def a_found(located, key):
    return bool(located.get(key) and located[key].get("id"))


def _anchor_key(anchor):
    from . import docs as plan_docs

    return plan_docs._key(anchor)
