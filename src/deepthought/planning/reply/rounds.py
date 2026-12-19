"""Planning in rounds: what a plan's replies show, the way a developer
designs a change.

A plan opens with the goal and what it is about. The first reply is a
picture of each thing the goal is about: who writes it, who reads it, who
calls it, and the entry points (routes, RPCs, consumers) above each. Every
later reply answers the plan as it stands, in piles:

- must change: places a step provably breaks;
- same job elsewhere?: places doing what a step's code does with no step
  of their own (the same data the goal is about, read or written the same
  way; another implementation of the same interface method);
- ask: the other questions the graph cannot settle;
- recheck: places whose code still fits but may now behave differently,
  folded to the entry points above them, never asked;
- decide: boundaries other code depends on (stored data, a served
  contract).

Every rule reads graph links only (reads, writes, calls, dispatch,
handles), the same in every language. Replies are short text: names,
places and pages, no ids.
"""

from __future__ import annotations

import re

from ...query import answer_format as fmt
from ...query import blast_radius as br

# Places listed per section of the first picture before the rest is cut.
_PICTURE_MOST = 12

FUNCTION_KINDS = ["Function", "Method", "Constructor", "StaticMethod"]

# Direct users of a node: who reads, writes or calls it (and, for a table
# or a type, its columns, fields and members).
_USERS = (
    "UNWIND $ids AS sid MATCH (s) WHERE elementId(s) = sid "
    "CALL (s) { "
    "MATCH (u)-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD"
    "|READS_VALUE|WRITES_VALUE|CALLS|REFERENCES_FUNCTION|USES_DEPENDENCY]->(s) "
    "RETURN u, type(r) AS rel "
    "UNION MATCH (s)-[:HAS_COLUMN|CONTAINS]->(m)"
    "<-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD|CALLS]-(u) "
    "RETURN u, type(r) AS rel } "
    "WITH u, rel WHERE u.kind IN $kinds AND u.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(u) AS id, u.name AS name, u.file_path AS file, "
    "u.start_line AS line, rel"
)
# The entry points above a declaration: a contract it (or code calling it,
# a few calls up) serves, or one its file registers at the line that
# refers to it.
_ENTRIES = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "OPTIONAL MATCH (h)-[:CALLS|USES_DEPENDENCY*0..6]->(u) "
    "WHERE h.repo_url = u.repo_url AND h.snapshot_id = u.snapshot_id "
    "WITH uid, h WHERE h IS NOT NULL "
    "CALL (h) { MATCH (h)-[:HANDLES|CONSUMES]->(c:Contract) RETURN c "
    "UNION MATCH (h)<-[ref:REFERENCES_FUNCTION]-() "
    "MATCH (f:File {repo_url: h.repo_url, snapshot_id: h.snapshot_id, "
    "path: ref.file_path})-[k:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE ref.line >= k.line AND ref.line <= coalesce(k.end_line, k.line) "
    "RETURN c } "
    "RETURN uid, collect(DISTINCT c.name) AS serves"
)
# Users that only serve other users of the same thing: helpers, folded.
# A user touching stored data itself is never folded.
_INNER = (
    "UNWIND $ids AS uid MATCH (u) WHERE elementId(u) = uid "
    "AND NOT (u)-[:READS|WRITES|READS_COLUMN|WRITES_COLUMN]->() "
    "MATCH (o)-[:CALLS*1..3]->(u) WHERE elementId(o) IN $ids AND o <> u "
    "RETURN DISTINCT uid"
)
# Stored data and contracts among nodes.
_KINDS = (
    "UNWIND $ids AS i MATCH (n) WHERE elementId(n) = i "
    "RETURN i AS id, n:DbTable OR n:DbColumn AS stored, n:Contract AS contract, "
    "coalesce(n.name, n.qualified_name) AS name"
)
# Tables a type among nodes is stored in: mapped to the table, or to some
# of its columns (an ORM model, a struct a query fills by column).
_STORED_AS = (
    "UNWIND $ids AS i MATCH (n) WHERE elementId(n) = i "
    "MATCH (n)-[:MAPS_TO|MAPS_COLUMN]->(d) "
    "OPTIONAL MATCH (t:DbTable)-[:HAS_COLUMN]->(d) "
    "WITH n, CASE WHEN d:DbTable THEN d.name ELSE t.name END AS table "
    "WHERE table IS NOT NULL "
    "RETURN n.name AS type, collect(DISTINCT table) AS tables"
)
# Contracts whose handler takes or answers a type among nodes.
_CONTRACT_TYPES = (
    "UNWIND $ids AS i MATCH (t) WHERE elementId(t) = i "
    "MATCH (h)-[:SIGNATURE_USES]->(t) MATCH (h)-[:HANDLES|CONSUMES]->(c:Contract) "
    "RETURN DISTINCT t.name AS type, c.name AS contract"
)
# Same data, same way: declarations reading or writing a node a step's
# code reads or writes, where the node is (or is part of) what the goal is
# about.
_SAME_DATA = (
    "UNWIND $seeds AS sid MATCH (s) WHERE elementId(s) = sid "
    "MATCH (s)-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|READS_FIELD|WRITES_FIELD]->(d) "
    "WHERE elementId(d) IN $about "
    "MATCH (p)-[r2]->(d) WHERE type(r2) = type(r) AND p <> s "
    "AND p.kind IN $kinds AND p.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(p) AS id, p.name AS name, p.file_path AS file, "
    "p.start_line AS line, s.name AS like, coalesce(d.name, d.qualified_name) AS data, "
    "type(r) AS rel"
)
# Peers a step's code calls a few calls down: its own helpers, which the
# step already covers.
_CALLED_BY_SEEDS = (
    "UNWIND $ids AS pid MATCH (p) WHERE elementId(p) = pid "
    "MATCH (s)-[:CALLS*1..3]->(p) WHERE elementId(s) IN $seeds "
    "RETURN DISTINCT pid"
)
# Of the given places, those reading or writing the goal's data (or a
# column or field of it), themselves or a call or two down, that do not
# call a step's code (a caller is reached by the change, not a peer).
_ON_GOAL_DATA = (
    "UNWIND $ids AS pid MATCH (p) WHERE elementId(p) = pid "
    "AND NOT EXISTS { MATCH (p)-[:CALLS|USES_DEPENDENCY*1..3]->(s) "
    "WHERE elementId(s) IN $seeds } "
    "MATCH (p)-[:CALLS*0..2]->()-[:READS|WRITES|READS_COLUMN|WRITES_COLUMN"
    "|READS_FIELD|WRITES_FIELD]->(d) "
    "WHERE elementId(d) IN $about "
    "OR EXISTS { MATCH (a)-[:HAS_COLUMN|CONTAINS]->(d) WHERE elementId(a) IN $about } "
    "RETURN DISTINCT pid"
)
# What a name the goal is about names: declarations, tables, columns and
# fields called that, or whose name ends with it after a dot
# (``Repo.get``, ``articles.title``).
_NAMED = (
    "MATCH (n) WHERE n.repo_url = $repo AND n.snapshot_id = $snapshot "
    "AND NOT n:File "
    "AND (n.name = $name OR n.qualified_name = $name "
    "OR n.name ENDS WITH $dotted OR n.qualified_name ENDS WITH $dotted) "
    "AND (n.file_path IS NULL OR NOT n.file_path CONTAINS '/node_modules/') "
    "RETURN elementId(n) AS id, (n.name = $name OR n.qualified_name = $name) AS exact "
    "LIMIT 50"
)
# Code that loads a value of a type (or of a type holding it) from stored
# data, where one caller loads it and then hands a value of the type to
# code that writes stored data: a load-then-save round trip. When the
# type gains a member, a loader that does not load it makes the save
# drop it.
_ROUND_TRIPS = (
    "UNWIND $types AS tid MATCH (t) WHERE elementId(t) = tid "
    "AND (t:Struct OR t:Class OR t:Interface OR t:TypeAlias OR t:Type) "
    "OPTIONAL MATCH (hd)-[:CONTAINS]->(:Symbol)-[:USES_TYPE|SIGNATURE_USES]->(t) "
    "WITH t, collect(DISTINCT hd) AS hs WITH hs + [t] AS ts "
    "MATCH (h)-[:CALLS|USES_DEPENDENCY*1..2]->(l0)-[rl:SIGNATURE_USES]->(x) "
    "WHERE x IN ts AND 'returns' IN rl.roles "
    "MATCH (h)-[:CALLS*1..2]->(w0)-[rw:SIGNATURE_USES]->(y) "
    "WHERE y IN ts AND 'takes' IN rw.roles AND w0 <> l0 "
    "MATCH (w0)-[:CALLS|DISPATCHES_TO*0..3]->()-[:WRITES|WRITES_COLUMN]->(wd) "
    "WHERE wd:DbTable OR wd:DbColumn "
    "OPTIONAL MATCH (wt:DbTable)-[:HAS_COLUMN]->(wd) "
    "WITH ts, h, l0, w0, collect(DISTINCT coalesce(wt, wd)) AS saved "
    "MATCH (l0)-[:CALLS|DISPATCHES_TO*0..3]->(l)-[rr:SIGNATURE_USES]->(z) "
    "WHERE z IN ts AND 'returns' IN rr.roles "
    "AND EXISTS { MATCH (l)-[:READS|READS_COLUMN]->(d) "
    "WHERE d IN saved OR EXISTS { MATCH (s)-[:HAS_COLUMN]->(d) WHERE s IN saved } } "
    "AND NOT EXISTS { MATCH (l)-[:WRITES|WRITES_COLUMN]->(d) WHERE d:DbTable OR d:DbColumn } "
    "AND l.file_path IS NOT NULL "
    "RETURN elementId(l) AS id, l.name AS name, l.file_path AS file, "
    "l.start_line AS line, h.name AS via, h.file_path AS via_file, "
    "w0.name AS saves, [x IN ts WHERE x = z][0].name AS type"
)
# Other implementations of the interface method a place implements.
_SAME_METHOD = (
    "UNWIND $ids AS uid MATCH (i)-[:DISPATCHES_TO]->(u) WHERE elementId(u) = uid "
    "MATCH (i)-[:DISPATCHES_TO]->(s) WHERE s <> u AND s.file_path IS NOT NULL "
    "RETURN DISTINCT elementId(s) AS id, s.name AS name, s.file_path AS file, "
    "s.start_line AS line, u.name AS like, i.name AS method"
)

_ROLE = {
    "READS": "reads",
    "READS_COLUMN": "reads",
    "READS_FIELD": "reads",
    "WRITES": "writes",
    "WRITES_COLUMN": "writes",
    "WRITES_FIELD": "writes",
}


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as s:
        return await (await s.run(query, **params)).data()


def _plain(why):
    """An engine reason as a short line: without its tier word ("exact:",
    "grouped:") or the folder it was grouped in."""
    why = re.sub(r"^(?:exact|grouped): ", "", why or "")
    return re.sub(r", in [\w./-]+(?=,|$)", "", why)


def _short_why(why, most=200):
    """A reason cut at a word boundary, never mid-word."""
    if len(why) <= most:
        return why
    return why[:most].rsplit(" ", 1)[0] + " ..."


def _entries_text(serves, most=3):
    s = sorted(serves or ())
    if not s:
        return ""
    more = f" +{len(s) - most}" if len(s) > most else ""
    return "  <- " + ", ".join(s[:most]) + more


def _line(name, file, line, why="", serves=()):
    at = f"{file}:{line}" if line else file
    return (
        f"  {fmt.short_name(name) or name}  {at}"
        + (f"  {why}" if why else "")
        + _entries_text(serves)
    )


async def named(service, repo_url, snapshot_id, name):
    """Element ids of what ``name`` names in the snapshot (``_NAMED``)."""
    rows = await _read(
        service,
        _NAMED,
        repo=repo_url,
        snapshot=snapshot_id,
        name=name,
        dotted="." + name,
    )
    # A name that names something exactly means that; a short name for a
    # member (``GetBookmarks``) means every one called that.
    exact = [r["id"] for r in rows if r["exact"]]
    return exact or [r["id"] for r in rows]


async def entries(service, ids):
    """``{element id: [contract names]}``: the entry points above each."""
    ids = sorted(i for i in ids if i)
    if not ids:
        return {}
    return {r["uid"]: r["serves"] for r in await _read(service, _ENTRIES, ids=ids)}


async def picture(service, repo_url, snapshot_id, subjects, lookup):
    """Round 0: who writes, reads and calls each subject, with the entry
    points above each. ``lookup(spec)`` resolves a subject to element
    ids."""
    lines = []
    for subject in subjects:
        ids = await lookup(subject)
        lines.append("")
        if not ids:
            lines.append(f"{subject}: nothing in the graph has this name")
            continue
        lines.append(subject)
        users = [
            u
            for u in await _read(service, _USERS, ids=sorted(ids), kinds=FUNCTION_KINDS)
            if not br._is_test(u["file"])
        ]
        serving = await entries(service, [u["id"] for u in users])
        inner = {
            r["uid"] for r in await _read(service, _INNER, ids=[u["id"] for u in users])
        }
        if not users:
            lines.append("  nothing in the graph writes, reads or calls it")
        for title, roles in (
            ("written by", ("WRITES",)),
            ("read by", ("READS",)),
            ("called by", ("CALLS", "REFERENCES_FUNCTION", "USES_DEPENDENCY")),
        ):
            mine = {u["id"]: u for u in users if u["rel"].startswith(roles)}
            if not mine:
                continue
            lines.append(f"  {title}")
            outer = sorted(
                (u for i, u in mine.items() if i not in inner),
                key=lambda x: (not serving.get(x["id"]), x["file"], x["line"] or 0),
            )
            # Places with an entry point above them first; a long list is
            # cut, naming the files of the rest.
            rest = outer[_PICTURE_MOST:]
            for u in outer[:_PICTURE_MOST]:
                lines.append(
                    "  "
                    + _line(u["name"], u["file"], u["line"], "", serving.get(u["id"]))
                )
            if rest:
                files = sorted({u["file"] for u in rest})
                lines.append(
                    f"    +{len(rest)} more in {len(files)} file(s): "
                    + ", ".join(files[:6])
                    + (" ..." if len(files) > 6 else "")
                )
            helpers = sorted(
                {
                    fmt.short_name(u["name"]) or u["name"]
                    for i, u in mine.items()
                    if i in inner
                }
            )
            if helpers:
                more = f" +{len(helpers) - 8}" if len(helpers) > 8 else ""
                lines.append(
                    f"    (+ helpers they call: {', '.join(helpers[:8])}{more})"
                )
    return lines


async def peers(service, repo_url, snapshot_id, about, seeds, listed):
    """Places doing the same job as a step's code with no step of their
    own: code reading or writing, the same way, the data the goal is about
    that a step's code reads or writes; and other implementations of the
    interface method a step's code or a listed place implements. Rows
    ``{id, file, line, name, why}``."""
    out = {}
    seeds = sorted(seeds)
    if about and seeds:
        rows = await _read(
            service, _SAME_DATA, seeds=seeds, about=sorted(about), kinds=FUNCTION_KINDS
        )
        # Code that writes the data does the writing job: its peers are the
        # other writers, not every reader.
        writers = {r["like"] for r in rows if _ROLE.get(r["rel"]) == "writes"}
        for r in rows:
            if r["like"] in writers and _ROLE.get(r["rel"]) != "writes":
                continue
            out.setdefault(
                r["id"],
                {
                    **r,
                    "why": f"also {_ROLE.get(r['rel'], 'uses')} {r['data']}, "
                    f"like {fmt.short_name(r['like']) or r['like']}",
                },
            )
    ids = sorted(set(seeds) | set(listed))
    if ids:
        for r in await _read(service, _SAME_METHOD, ids=ids):
            out.setdefault(
                r["id"],
                {
                    **r,
                    "why": f"implements {r['method']} like "
                    f"{fmt.short_name(r['like']) or r['like']}",
                },
            )
    out = {
        i: r
        for i, r in out.items()
        if i not in set(seeds) and not br._is_test(r["file"])
    }
    if out:
        helpers = {
            r["pid"]
            for r in await _read(
                service, _CALLED_BY_SEEDS, ids=sorted(out), seeds=seeds
            )
        }
        out = {i: r for i, r in out.items() if i not in helpers}
    return list(out.values())


async def on_goal_data(service, ids, about, seeds):
    """Of ``ids``, those working on the data the goal is about (see
    ``_ON_GOAL_DATA``). With nothing the goal is about, all of them."""
    ids = sorted(ids)
    if not about or not ids:
        return set(ids)
    rows = await _read(
        service, _ON_GOAL_DATA, ids=ids, about=sorted(about), seeds=sorted(seeds)
    )
    return {r["pid"] for r in rows}


async def round_trips(service, types, seeds):
    """Loaders a type's new member must reach (``_ROUND_TRIPS``), for the
    types among ``types`` a step changes the shape of; places a step
    already changes are left out. Rows ``{id, file, line, name, why}``."""
    if not types:
        return []
    out = {}
    for r in await _read(service, _ROUND_TRIPS, types=sorted(types)):
        if (
            r["id"] in seeds
            or br._is_test(r["file"])
            or br._is_test(r["via_file"] or "")
        ):
            continue
        out.setdefault(
            r["id"],
            {
                **r,
                "why": f"loads {r['type']} that {fmt.short_name(r['via']) or r['via']} "
                f"then saves through {fmt.short_name(r['saves']) or r['saves']}: "
                "load the new member too, or the save drops it",
            },
        )
    return list(out.values())


# Reply keys that say a change was refused or needs more.
_REFUSALS = (
    "not_added",
    "not_decided",
    "not_found",
    "not_removed",
    "refused",
    "error",
    "unknown",
)


def refusals(reply):
    """``REFUSED`` lines, one per refused step or decision, each whole:
    what was refused and what to do instead."""
    out = []
    for key in _REFUSALS:
        value = (reply or {}).get(key)
        items = value if isinstance(value, list) else [value] if value else []
        for item in items:
            if isinstance(item, dict):
                what = item.get("target") or item.get("place") or ""
                says = item.get("says") or item.get("why") or item.get("reason")
                text = f"{what}: {says}" if what and says else str(says or item)
                picks = item.get("did_you_mean") or ()
                if picks:
                    text += " Did you mean: " + ", ".join(picks[:5])
            else:
                text = str(item)
            out.append(f"REFUSED  {text}")
    return out


async def render(plan, reply, *, reached, decisions, steps, step_nodes, blocking=()):
    """One round as text: the goal, the plan's steps, and the piles of
    what the steps reach. ``reached`` and ``decisions`` are the planner's
    (``loop._reached``, ``loop._decisions``), ``steps`` its steps and
    ``step_nodes`` ``{step id: (element ids, op)}``."""
    service = plan["service"]
    out = [f"GOAL  {plan.get('title') or ''}"]
    refused = refusals(reply)
    out += refused
    if not steps:
        return out
    out += ["", "PLAN"]
    for ident, s in steps.items():
        out.append(f"  {ident}  {_step_line(s)}")
    must, same, ask, recheck, decided = [], [], [], [], []
    # A step's own code, reached again at a line inside it, is the step.
    own = {
        (row["place"].file, fmt.short_name(row["place"].name) or row["place"].name)
        for row in reached.values()
        if row["kind"] == "step"
    }
    own_nodes = {i for nodes, _ in step_nodes.values() for i in nodes}
    # Questions that keep the plan from green come first, as the engine
    # words them; their places are not listed again.
    held_back = {a for _, anchors in blocking for a in anchors}
    for anchor, row in reached.items():
        place = row["place"]
        if place.test or row["kind"] == "step" or anchor in held_back:
            continue
        if (
            row.get("node") in own_nodes
            or (place.file, fmt.short_name(place.name) or place.name) in own
        ):
            continue
        made = decisions.get(anchor)
        if made:
            decided.append((place, made))
            continue
        why = _plain(row.get("why") or row.get("group_label") or place.mechanism or "")
        item = (place, why, row.get("node"), row)
        if row["kind"] in ("forced", "member"):
            must.append(item)
        elif row["kind"] == "sibling":
            same.append(item)
        elif row["kind"] in ("stated", "exit"):
            if row.get("asked") or row["kind"] == "exit":
                ask.append(item)
            else:
                recheck.append(item)
        else:
            recheck.append(item)
    # One line per function: a place reached at several lines, or by two
    # rules, is listed once, in the strongest pile.
    seen = {(p.file, fmt.short_name(p.name) or p.name) for p, _ in decided}
    for items in (must, same, ask, recheck):
        kept = []
        for item in sorted(items, key=lambda x: (x[0].file, x[0].line or 0)):
            key = (item[0].file, fmt.short_name(item[0].name) or item[0].name)
            if key not in seen:
                seen.add(key)
                kept.append(item)
        items[:] = kept
    serving = await entries(
        service, [n for _, _, n, _ in must + same + ask + recheck if isinstance(n, str)]
    )

    def pile(title, items, most):
        if not items:
            return
        out.extend(["", title])
        items = sorted(items, key=lambda x: (x[0].file, x[0].line or 0))
        for place, why, node, row in items[:most]:
            tag = "  (in the plan)" if row.get("auto") == "suggested" else ""
            # A place asked as part of a group is answered by the group's id.
            group = row.get("group") if row.get("tier") == "grouped" else None
            why = (f"[{group}] " if group else "") + _short_why(why)
            out.append(
                _line(place.name, place.file, place.line, why, serving.get(node)) + tag
            )
        if len(items) > most:
            files = sorted({p.file for p, *_ in items[most:]})
            out.append(
                f"  +{len(items) - most} more in {len(files)} file(s): "
                + ", ".join(files[:5])
            )

    if blocking:
        out.extend(["", "KEEPS THE PLAN FROM GREEN  (answer these first)"])
        out.extend(f"  {_plain(text)}" for text, _ in list(blocking)[:8])
        if len(blocking) > 8:
            out.append(f"  +{len(blocking) - 8} more")
    pile("MUST CHANGE", must, 20)
    pile("SAME JOB ELSEWHERE?  (no step yet: change, or covered by a step)", same, 10)
    pile("ASK", ask, 8)
    # Recheck places are folded to their entry points: a page or API to
    # try once, not functions to read.
    if recheck:
        out.extend(["", "RECHECK  (not asked)"])
        by_entry = {}
        for place, why, node, row in recheck:
            key = tuple(sorted(serving.get(node) or ())) or ("(no entry point found)",)
            by_entry.setdefault(key, []).append(place)
        for key, places in sorted(by_entry.items(), key=lambda kv: -len(kv[1]))[:8]:
            names = sorted({fmt.short_name(p.name) or p.name for p in places})
            shown = ", ".join(key[:3]) + (f" +{len(key) - 3}" if len(key) > 3 else "")
            out.append(
                f"  {shown}: {', '.join(names[:4])}"
                + (f" +{len(names) - 4}" if len(names) > 4 else "")
            )
        if len(by_entry) > 8:
            out.append(f"  +{len(by_entry) - 8} more entry point group(s)")
    bounds = await _boundaries(service, step_nodes, steps)
    if bounds:
        out.extend(["", "DECIDE"] + [f"  {b}" for b in bounds])
    if decided:
        out.extend(["", f"DECIDED  {len(decided)}"])
        for place, made in decided[:8]:
            reason = (made.get("reason") or "")[:100]
            out.append(
                f"  {fmt.short_name(place.name) or place.name}: {made['verdict']}"
                + (f" ({reason})" if reason else "")
            )
        if len(decided) > 8:
            out.append(f"  +{len(decided) - 8} more")
    open_ = (
        len(blocking)
        + len(same)
        + len(ask)
        + sum(1 for x in must if x[3].get("auto") is None)
    )
    out.extend(
        [
            "",
            (
                f"NEXT  {open_} line(s) to answer: a step where code changes, or "
                'decide=[{"places": [...], "verdict": "change" | "covered" | '
                '"not_same", "reason": ...}]'
            )
            if open_
            else "NEXT  the refused change(s) above are not in the plan: send "
            "them again as the refusal says"
            if refused
            else "NEXT  nothing left to answer: walk the plan against the goal, "
            "then checkPlan(report=true) for the final plan",
        ]
    )
    return out


_ASPECT = {
    "behaviour": "change behaviour",
    "signature": "change header",
    "name": "rename",
    "location": "move",
}


def _step_line(step):
    """``op target[.name] [parts]: what``: a step as a developer says it."""
    op = step.get("op") or ""
    if op == "modify":
        op = _ASPECT.get(step.get("aspect"), "change")
    target = step.get("target") or ""
    if step.get("op") == "add" and step.get("name"):
        kind = f"{step['kind']} " if step.get("kind") else ""
        target = (
            f"{kind}{step['name']} to {target}" if target else f"{kind}{step['name']}"
        )
    elif step.get("name") or step.get("to"):
        target += f" -> {step.get('name') or step.get('to')}"
    parts = f" [{', '.join(step['parts'])}]" if step.get("parts") else ""
    what = step.get("note") or step.get("signature") or ""
    return f"{op} {target}{parts}" + (f": {what}" if what else "")


_SHAPE_OPS = frozenset({"add", "change_signature", "remove", "rename"})


async def _boundaries(service, step_nodes, steps=None):
    """What a step changes that other code depends on: stored data (its
    rows need a migration) and served contracts (their callers outside)."""
    ids = sorted({i for nodes, _ in step_nodes.values() for i in nodes})
    if not ids:
        return []
    lines = []
    for r in await _read(service, _KINDS, ids=ids):
        if r["stored"]:
            lines.append(
                f"{r['name']}: stored data changes; existing rows need a migration"
            )
        elif r["contract"]:
            lines.append(f"{r['name']}: served contract changes; its outside callers")
    # A step adding or reshaping members of a type stored in a table: the
    # table needs the column too, or the member stays out of it on purpose.
    shaped = sorted(
        {
            i
            for sid, (nodes, op) in step_nodes.items()
            if op in _SHAPE_OPS
            or (steps or {}).get(sid, {}).get("aspect") in ("signature", "name")
            for i in nodes
        }
    )
    for r in await _read(service, _STORED_AS, ids=shaped) if shaped else ():
        tables = ", ".join(sorted(r["tables"]))
        lines.append(
            f"{r['type']}: stored in {tables}; a new or changed member needs "
            "its column and a migration, or stays out of the table on purpose"
        )
    served = {}
    for r in await _read(service, _CONTRACT_TYPES, ids=ids):
        served.setdefault(r["type"], set()).add(r["contract"])
    for type_, contracts in served.items():
        names = sorted(contracts)
        more = f" +{len(names) - 4}" if len(names) > 4 else ""
        lines.append(
            f"{type_}: changes what {', '.join(names[:4])}{more} take or answer; "
            "their outside callers"
        )
    return list(dict.fromkeys(lines))
