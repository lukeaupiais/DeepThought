"""Decision documents of a plan, kept in the graph.

A plan's steps say what changes; its decision documents say why. Each
document holds a title, the context it was written in, the rationale, the
constraints the change must respect and the acceptance criteria that say it
is done, and it is about code (the nodes it names) and motivates steps of
the plan. Documents are written with ``editPlan(document=...)`` and every
version is a plan commit (kind ``document``), so they share the plan's
history: diff, revert, draft and main branches, and they stay after the plan
is merged as the record of what was decided and why.

Each document is also written as a ``DesignDecision`` node, linked to the
plan (``IN_PLAN``), the steps it motivates (``MOTIVATES``) and the code it is
about (``CONCERNS``), so queryGraph reads decisions next to the code.

Anchors outlive indexes. A document names code by its qualified name (a
file by its path), never by a graph id or a line, and records a fingerprint
of what the node was when the document was written: the digest of its own
text where the index recorded one (a declaration's source, a file's bytes),
otherwise its properties other than positions, what it links to and what it
holds (fields, columns, members). A declaration also records the fingerprint
of its code (``code_identity``: its text without position or its own name),
so on a newer snapshot code that was renamed or moved to another module is
found again: the one declaration of the same kind, new since the document's
snapshot, holding the same code. A document is **stale** when code it is
about is gone or its text changed, or when a step it motivates left the
plan. A stale document is flagged, never rewritten: the
person or agent decides whether the decision still holds.

Nothing here depends on a language, framework or codebase: an anchor is any
node the graph holds.
"""

from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
import json
import re

from . import code_identity as ci

STATUSES = ("proposed", "accepted", "superseded", "rejected")
_TEXT = ("title", "context", "rationale", "status", "supersedes")
_LISTS = ("constraints", "acceptance", "about", "steps")
FIELDS = ("id",) + _TEXT + _LISTS

# Properties that say where a node is, or which index wrote it, not what it
# is: a node that only moved keeps its fingerprint.
_POSITION = frozenset(
    {
        "snapshot_id",
        "line",
        "start_line",
        "end_line",
        "column",
        "end_column",
        "start_column",
        "declared_in",
        "definition_id",
        "source_definition_id",
        "coordinate_encoding",
        "lines",
        "scope",
    }
)
# Links that place a node rather than say what it does.
_PLACING = ["PART_OF", "DEFINES", "DECLARES", "IN_PLAN"]
_HOLDING = ["CONTAINS", "HAS_FIELD", "HAS_COLUMN"]


def normal(document, known=None):
    """A document change as given, checked: ``id`` names an existing
    document to revise (only the fields given change), otherwise a new one
    needs a ``title``."""
    if not isinstance(document, dict) or not document:
        raise ValueError("document is an object: title, rationale, constraints, ...")
    unknown = sorted(set(document) - set(FIELDS))
    if unknown:
        raise ValueError(f"unknown document fields {unknown}; use {', '.join(FIELDS)}")
    out = {}
    for key in _TEXT + ("id",):
        value = document.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"document {key} must be nonempty text")
        out[key] = value.strip()
    for key in _LISTS:
        value = document.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(
            isinstance(v, str) and v.strip() for v in value
        ):
            raise ValueError(f"document {key} must be a list of nonempty text")
        out[key] = [v.strip() for v in value]
    if out.get("status", "proposed") not in STATUSES:
        raise ValueError(f"document status is one of {', '.join(STATUSES)}")
    if "id" in out and known is not None and out["id"] not in known:
        raise ValueError(
            f"the plan has no document {out['id']!r}; leave id out to add one"
        )
    if "id" not in out and not out.get("title"):
        raise ValueError("a new document needs a title")
    return out


def documents(plan):
    """The documents in force: ``{id: document}``, each the fields of every
    version laid over the last, with ``version``, ``commit_id`` (the latest)
    and ``history`` (every commit that wrote it). Reverted commits do not
    count."""
    out = OrderedDict()
    for commit in plan["commits"]:
        if commit["commit_id"] in plan["reverted"]:
            continue
        change = commit["change"]
        if change.get("kind") != "document":
            continue
        doc = change["document"]
        current = out.get(doc["id"]) or {
            "id": doc["id"],
            "status": "proposed",
            "anchors": [],
            "history": [],
        }
        current = {**current, **{k: v for k, v in doc.items() if k != "anchors"}}
        if "anchors" in doc:
            current["anchors"] = doc["anchors"]
        current["history"] = current["history"] + [commit["commit_id"]]
        current["version"] = len(current["history"])
        current["commit_id"] = commit["commit_id"]
        current["at"] = commit.get("at")
        out[doc["id"]] = current
    return out


def next_id(plan):
    used = {
        c["change"]["document"]["id"]
        for c in plan["commits"]
        if c["change"].get("kind") == "document"
    }
    n = 1
    while f"d{n}" in used:
        n += 1
    return f"d{n}"


# ------------------------------------------------------------ fingerprints

_FINGERPRINT = """
UNWIND $ids AS id
MATCH (n) WHERE elementId(n) = id
CALL (n) {
  OPTIONAL MATCH (n)-[r]->(m)
  WHERE NOT type(r) IN $placing AND NOT type(r) IN $holding
    AND NOT m:Plan AND NOT m:PlanStep AND NOT m:PlanChange
  RETURN collect(DISTINCT type(r) + '>' +
         coalesce(m.qualified_name, m.path, m.name, '')) AS out
}
CALL (n) {
  OPTIONAL MATCH (n)-[h]->(c) WHERE type(h) IN $holding
  RETURN collect(DISTINCT type(h) + '>' + coalesce(c.qualified_name, c.name, '')
         + ':' + coalesce(c.kind, c.type, '')) AS parts
}
RETURN id, labels(n) AS labels, properties(n) AS props, out, parts
"""

_FIND = """
UNWIND $anchors AS a
OPTIONAL MATCH (n:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id,
                             qualified_name: a.qualified_name})
WHERE a.qualified_name IS NOT NULL
OPTIONAL MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id,
                        path: a.path})
WHERE a.qualified_name IS NULL AND a.path IS NOT NULL
WITH a, coalesce(n, f) AS n
RETURN a.key AS key, elementId(n) AS id,
       coalesce(n.file_path, n.path) AS file, n.start_line AS line
"""


def _positional(key):
    return (
        key in _POSITION
        or key.startswith("_")
        or key.endswith(("_line", "_column", "_sources"))
        or "_range" in key
    )


def _digest(row):
    props = row["props"] or {}
    # A declaration's own text, when the index recorded it, says exactly
    # whether it changed; its position and its neighbours' changes do not.
    for text_key in ("source_sha256", "file_sha256"):
        if props.get(text_key):
            payload = [sorted(row["labels"] or []), props[text_key]]
            return sha256(json.dumps(payload).encode()).hexdigest()[:16]
    kept = {k: v for k, v in props.items() if not _positional(k)}
    start, end = props.get("start_line"), props.get("end_line")
    if isinstance(start, int) and isinstance(end, int):
        kept["_span"] = end - start
    payload = {
        "labels": sorted(row["labels"] or []),
        "props": kept,
        "out": sorted(row["out"] or []),
        "parts": sorted(row["parts"] or []),
    }
    text = json.dumps(payload, sort_keys=True, default=str)
    return sha256(text.encode()).hexdigest()[:16]


async def _rows(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


def _kind(labels):
    """The node's own label (not the shared ``GraphNode``/``Symbol``)."""
    own = sorted(set(labels or ()) - {"GraphNode", "Symbol", "Contract"})
    return own[0] if own else None


async def fingerprints(service, ids, *, detail=False):
    """``{element id: fingerprint}`` of the given nodes; with ``detail``,
    ``{element id: {fingerprint, code, kind}}`` where ``code`` is the
    rename-proof fingerprint of a declaration's source (None without one)."""
    if not ids:
        return {}
    rows = await _rows(
        service,
        _FINGERPRINT,
        ids=sorted(set(ids)),
        placing=_PLACING,
        holding=_HOLDING,
    )
    if not detail:
        return {row["id"]: _digest(row) for row in rows}
    return {
        row["id"]: {
            "fingerprint": _digest(row),
            "code": ci.fingerprint(
                (row["props"] or {}).get("source_code"),
                (row["props"] or {}).get("name"),
            ),
            "kind": _kind(row["labels"]),
        }
        for row in rows
    }


async def anchors(service, specs, repo_url, snapshot_id):
    """Each ``about`` name resolved on the snapshot to a stable anchor:
    ``{about, name, qualified_name | path, file, line, fingerprint}``. A name
    the snapshot does not hold is kept as ``new`` (code the plan adds), and is
    never stale."""
    from . import plan_overlay as ov

    out = []
    for spec in specs:
        node, ids = await ov.lookup(service, spec, repo_url, snapshot_id)
        if node is None:
            out.append({"about": spec, "name": spec, "status": "new"})
            continue
        row = await _rows(
            service,
            "MATCH (n) WHERE elementId(n) IN $ids AND "
            "coalesce(n.qualified_name, n.path) IN [$qn, $file] "
            "RETURN elementId(n) AS id, n.qualified_name AS qn, n.path AS path, "
            "n:File AS file_node LIMIT 1",
            ids=ids,
            qn=node.get("qualified_name"),
            file=node.get("file"),
        )
        if not row:
            out.append({"about": spec, "name": spec, "status": "new"})
            continue
        row = row[0]
        printed = (await fingerprints(service, [row["id"]], detail=True)).get(
            row["id"]
        ) or {}
        anchor = {
            "about": spec,
            "name": node.get("name") or spec,
            "file": node.get("file"),
            "line": node.get("line"),
            "fingerprint": printed.get("fingerprint"),
            "snapshot": snapshot_id,
        }
        if printed.get("code"):
            anchor |= {"code": printed["code"], "kind": printed["kind"]}
        if row["file_node"]:
            anchor["path"] = row["path"]
        else:
            anchor["qualified_name"] = row["qn"]
        out.append(anchor)
    return out


def _key(anchor):
    return anchor.get("qualified_name") or anchor.get("path") or anchor["about"]


_NEW_OF_KIND = """
MATCH (n:`{kind}` {{repo_url: $repo_url, snapshot_id: $snapshot_id}})
WHERE n.source_code IS NOT NULL
  AND NOT EXISTS {{
    MATCH (o:GraphNode {{repo_url: $repo_url, snapshot_id: $then,
                         qualified_name: n.qualified_name}})
  }}
RETURN elementId(n) AS id, n.name AS name, n.qualified_name AS qn,
       n.source_code AS code, coalesce(n.file_path, n.path) AS file,
       n.start_line AS line
"""


async def _followed(service, lost, repo_url, snapshot_id, cache):
    """Declarations that were renamed or moved: for each lost anchor with a
    code fingerprint, the one declaration of the same kind, new since the
    anchor's snapshot, holding the same code. ``{key: row}``."""
    out = {}
    groups = {}
    for key, a in lost.items():
        if a.get("code") and a.get("kind") and a.get("snapshot") != snapshot_id:
            groups.setdefault((a["kind"], a["snapshot"]), {})[key] = a
    for (kind, then), group in groups.items():
        if not re.fullmatch(r"\w+", kind):
            continue
        memo = (kind, then, snapshot_id)
        if memo not in cache:
            try:
                rows = await _rows(
                    service,
                    _NEW_OF_KIND.format(kind=kind),
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    then=then,
                )
            except Exception:  # noqa: BLE001 - not found, never a failure
                rows = []
            by_code = {}
            for r in rows:
                fp = ci.fingerprint(r["code"], r["name"])
                if fp:
                    by_code.setdefault(fp, []).append(r)
            cache[memo] = by_code
        for key, a in group.items():
            hits = cache[memo].get(a["code"]) or []
            if len(hits) == 1:
                out[key] = hits[0]
    return out


async def locate(service, docs, repo_url, snapshot_id, cache=None):
    """Where each document's code is on ``snapshot_id``:
    ``{anchor key: {id, file, line, fingerprint, code, now}}`` (``id`` None
    when gone; ``now`` the qualified name when the code was renamed or
    moved). ``cache`` keeps the search for renamed code between calls."""
    wanted, anchor_of = {}, {}
    for doc in docs.values():
        for a in doc.get("anchors") or ():
            if a.get("status") == "new":
                continue
            wanted[_key(a)] = {
                "key": _key(a),
                "qualified_name": a.get("qualified_name"),
                "path": a.get("path"),
            }
            anchor_of[_key(a)] = a
    if not wanted:
        return {}
    rows = await _rows(
        service,
        _FIND,
        anchors=list(wanted.values()),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    found = {}
    for row in rows:
        if row["id"] and row["key"] not in found:
            found[row["key"]] = row
    lost = {k: anchor_of[k] for k in wanted if k not in found}
    moved = await _followed(
        service, lost, repo_url, snapshot_id, {} if cache is None else cache
    )
    for key, row in moved.items():
        found[key] = {**row, "now": row["qn"]}
    printed = await fingerprints(
        service, [r["id"] for r in found.values()], detail=True
    )
    out = {}
    for key in wanted:
        row = found.get(key)
        if row is None:
            out[key] = {"id": None, "file": None, "line": None, "fingerprint": None}
            continue
        p = printed.get(row["id"]) or {}
        out[key] = {
            "id": row["id"],
            "file": row["file"],
            "line": row["line"],
            "fingerprint": p.get("fingerprint"),
            "code": p.get("code"),
        }
        if row.get("now"):
            out[key]["now"] = row["now"]
    return out


def stale(docs, located, steps):
    """``{document id: [reason, ...]}`` for documents whose code is gone or
    changed since they were written, or whose motivated steps left the
    plan. ``steps`` is the plan's current step ids."""
    out = {}
    for ident, doc in docs.items():
        if doc.get("status") in ("superseded", "rejected"):
            continue
        reasons = []
        for a in doc.get("anchors") or ():
            if a.get("status") == "new":
                continue
            now = located.get(_key(a))
            where = a.get("file") or ""
            if now is None or now["id"] is None:
                reasons.append(f"{a['name']} ({where}) is gone from the code")
            elif (
                now.get("code") != a["code"]
                if a.get("code") and now.get("code")
                else a.get("fingerprint") and now["fingerprint"] != a["fingerprint"]
            ):
                at = f"{now['file']}:{now['line']}" if now.get("line") else now["file"]
                reasons.append(f"{a['name']} ({at}) changed since the decision")
        for step in doc.get("steps") or ():
            if step not in steps:
                reasons.append(f"step {step} is no longer in the plan")
        if reasons:
            out[ident] = reasons
    return out


# ------------------------------------------------------------- the graph

_CLEAR = """
MATCH (d:DesignDecision {plan_id: $plan_id, branch: $branch})
DETACH DELETE d
"""

_WRITE = """
MATCH (p:Plan {plan_id: $plan_id})
UNWIND $rows AS r
CREATE (d:DesignDecision {plan_id: $plan_id, branch: $branch, doc_id: r.id,
        title: r.title, status: r.status, context: r.context,
        rationale: r.rationale, constraints: r.constraints,
        acceptance: r.acceptance, about: r.about, version: r.version,
        commit_id: r.commit_id, stale: r.stale, stale_reasons: r.reasons,
        plan_snapshot: $snapshot})
CREATE (d)-[:IN_PLAN]->(p)
WITH d, r
CALL (d, r) {
  MATCH (s:PlanStep {plan_id: $plan_id, branch: $branch})
  WHERE s.step_id IN r.steps
  MERGE (d)-[:MOTIVATES]->(s)
}
CALL (d, r) {
  MATCH (n) WHERE elementId(n) IN r.nodes
  MERGE (d)-[:CONCERNS]->(n)
}
"""


async def write(service, plan, docs, located, flagged):
    """Write the documents in force as ``DesignDecision`` nodes of the plan's
    branch, linked to its steps and to their code on the plan's snapshot."""
    rows = []
    for ident, doc in docs.items():
        nodes = [
            located[_key(a)]["id"]
            for a in doc.get("anchors") or ()
            if a.get("status") != "new"
            and located.get(_key(a))
            and located[_key(a)]["id"]
        ]
        rows.append(
            {
                "id": ident,
                "title": doc.get("title"),
                "status": doc.get("status"),
                "context": doc.get("context"),
                "rationale": doc.get("rationale"),
                "constraints": doc.get("constraints") or [],
                "acceptance": doc.get("acceptance") or [],
                "about": doc.get("about") or [],
                "steps": doc.get("steps") or [],
                "version": doc["version"],
                "commit_id": doc["commit_id"],
                "stale": ident in flagged,
                "reasons": flagged.get(ident) or [],
                "nodes": nodes,
            }
        )
    async with service.driver.session(
        database=service.database, default_access_mode="WRITE"
    ) as session:
        params = {"plan_id": plan["plan_id"], "branch": plan["branch"]}
        await (await session.run(_CLEAR, params)).consume()
        if rows:
            await (
                await session.run(
                    _WRITE, {**params, "rows": rows, "snapshot": plan["snapshot_id"]}
                )
            ).consume()


def lines(docs, flagged):
    """One line per document for answers."""
    out = []
    for ident, doc in docs.items():
        text = f"{ident} [{doc.get('status')}] {doc.get('title')}"
        if doc.get("steps"):
            text += f" (motivates {', '.join(doc['steps'])})"
        if ident in flagged:
            text += " STALE: " + "; ".join(flagged[ident])
        out.append(text)
    return out


# ------------------------------------------------------------- markdown


def _place(p):
    return f"{p['file']}:{p['line']}" if p.get("line") else p.get("file") or p["place"]


def markdown(exported, docs, flagged, history=None):
    """The plan as a design document a person reviews in a pull request."""
    out = [f"# {exported.get('intent') or exported['plan']}", ""]
    out.append(
        f"Plan `{exported['plan']}` on branch `{exported['branch']}`, "
        f"repository `{exported['repo']}`, snapshot `{exported['snapshot']}`."
    )
    out.append("")
    out.append("## Decisions")
    out.append("")
    if not docs:
        out.append("No decision documents yet.")
        out.append("")
    for ident, doc in docs.items():
        out.append(f"### {ident}: {doc.get('title')}")
        out.append("")
        status = f"Status: **{doc.get('status')}**, version {doc.get('version')}"
        if doc.get("supersedes"):
            status += f", supersedes {doc['supersedes']}"
        out.append(status + ".")
        if ident in flagged:
            out.append("")
            out.append("> **Stale.** " + " ".join(r + "." for r in flagged[ident]))
        for title, key in (("Context", "context"), ("Rationale", "rationale")):
            if doc.get(key):
                out += ["", f"**{title}.** {doc[key]}"]
        for title, key in (
            ("Constraints", "constraints"),
            ("Acceptance criteria", "acceptance"),
        ):
            if doc.get(key):
                out += ["", f"**{title}:**", ""]
                out += [f"- {item}" for item in doc[key]]
        about = [
            a["name"]
            + (
                " (new)"
                if a.get("status") == "new"
                else f" (`{_place(a)}`)"
                if a.get("file")
                else ""
            )
            for a in doc.get("anchors") or ()
        ]
        if about:
            out += ["", "**About:** " + ", ".join(about)]
        if doc.get("steps"):
            out += ["", "**Motivates steps:** " + ", ".join(doc["steps"])]
        out.append("")
    out += ["## Steps", ""]
    for step in exported.get("steps") or ():
        text = f"- `{step.get('id')}` {step.get('op')} `{step.get('target') or step.get('name')}`"
        if step.get("to"):
            text += f" to `{step['to']}`"
        if step.get("note"):
            text += f": {step['note']}"
        out.append(text)
    if not exported.get("steps"):
        out.append("No steps yet.")
    out.append("")
    by_verdict = OrderedDict(
        (v, []) for v in ("change", "covered", "not_affected", "open")
    )
    for p in exported.get("places") or ():
        by_verdict.setdefault(p["verdict"], []).append(p)
    titles = {
        "change": "Places that change",
        "covered": "Places a step covers",
        "not_affected": "Places decided not affected",
        "open": "Places still without a decision",
    }
    for verdict, places in by_verdict.items():
        if not places:
            continue
        out += [f"## {titles.get(verdict, verdict)} ({len(places)})", ""]
        for p in places:
            text = f"- `{_place(p)}` {p['name']}"
            if p.get("reason"):
                text += f": {p['reason']}"
            out.append(text)
        out.append("")
    if history:
        out += ["## History", ""]
        for c in history:
            out.append(
                f"- `{c['commit_id']}` {c.get('at') or ''} {c.get('author') or ''}: "
                f"{c.get('message') or ''}".rstrip()
            )
        out.append("")
    return "\n".join(out).rstrip() + "\n"
