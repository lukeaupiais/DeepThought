"""A change read at every level: function, flow, part, area and system.

``compare`` marks each flow a change reaches. A developer judges a change
higher up too: which parts (the packages a build manifest declares, the
same bound a flow's walk keeps to), which contracts and which data it
changes. ``roll_up`` lifts the flow marks to those levels:

- a **function** the change touches lists the flows that run it;
- a **part** holds the flows that start in its files; an **area** (a
  grouping the repository declares, ``Area -GROUPS-> Component``) holds
  its parts, and the **system** holds everything;
- a **contract** holds the flows that serve or consume it, and is changed
  itself (``proven``) where a changed flow starts or stops sending to it;
- **data** (a table or column) is changed where a changed flow starts or
  stops reading or writing it, and looked at where a flow reads data a
  changed flow writes.

Each level takes the strongest mark of what it holds (``MARKS`` order),
with counts per mark, so a reviewer reads top down and drills only into
what is not proven. Nothing here reads a name: parts come from build
manifests, areas from the repository's own declarations, and contracts and
data from the links the flows carry.
"""

from __future__ import annotations

from collections import defaultdict

from .compare import MARKS
from .walk import processes

LEVELS = ("system", "areas", "parts", "contracts", "data", "functions")
DATA_KINDS = ("DbTable", "DbColumn")
# Signature words (``flows.signature``) whose element is data or a contract.
_DATA_WORDS = ("reads", "writes")
_SEND_WORDS = ("sends",)

_AREAS = (
    "MATCH (a:Area)-[:GROUPS]->(c:Component) WHERE c.qualified_name IN $parts "
    "RETURN c.qualified_name AS part, a.qualified_name AS area, "
    "coalesce(a.name, a.qualified_name) AS name"
)

_PART_NAMES = (
    "MATCH (c:Component) WHERE c.qualified_name IN $parts "
    "RETURN c.qualified_name AS part, "
    "coalesce(c.display_name, c.name, c.qualified_name) AS name"
)


def strongest(marks, order=MARKS):
    """The strongest of ``marks`` (first in ``order``), or None."""
    found = [m for m in marks if m in order]
    return min(found, key=order.index) if found else None


def _counts(marks, order=MARKS):
    out = {m: 0 for m in order}
    for m in marks:
        if m in out:
            out[m] += 1
    return {m: n for m, n in out.items() if n}


def start_file(entry):
    """The file a flow starts in, from its ``start.at`` (``file:line``)."""
    at = (entry.get("start") or {}).get("at") or ""
    file, sep, line = at.rpartition(":")
    return file if sep and line.isdigit() else at or None


def element(word):
    """``(kind, element kind, what)`` of one signature string
    (``"writes DbColumn items.price"``), or None for checks, answers and
    takes, whose elements are neither data nor a contract."""
    kind, _, rest = word.partition(" ")
    if kind not in _DATA_WORDS + _SEND_WORDS:
        return None
    what_kind, _, what = rest.partition(" ")
    what, _, _ = what.partition(" keys ")
    return kind, what_kind, what


def _level(key, name, entries, order=MARKS):
    marks = [e["mark"] for e in entries]
    return {
        "key": key,
        "name": name,
        "mark": strongest(marks, order),
        "counts": _counts(marks, order),
        "flows": sorted(e["id"] for e in entries),
    }


def roll_up(changes, homes, areas=None, names=None, order=MARKS):
    """The levels of one ``compare`` result (see the module).

    ``homes``: {file: part key} of the files flows start in; ``areas``:
    {part key: [(area key, area name)]}; ``names``: {part key: name};
    ``order``: the marks, strongest first (``MARKS``, or the verdicts of
    a plan checked against its code). Returns ``{system, areas, parts,
    contracts, data, functions}``, each level's entries strongest first.
    Contracts and data a flow's ``added`` or ``removed`` elements name are
    marked by the flow (``MARKS``: proven where a send or a data element
    changes)."""
    areas, names = areas or {}, names or {}
    marks_order = order is MARKS

    def lift(key, name, entries):
        return _level(key, name, entries, order)

    flows = changes["flows"]
    by_part = defaultdict(list)
    for e in flows:
        by_part[homes.get(start_file(e))].append(e)
    parts = [
        {
            **lift(part, names.get(part, part) if part else None, entries),
            "changed_code": sorted(
                {name for e in entries for name in e.get("changed_code") or ()}
            ),
        }
        for part, entries in by_part.items()
    ]
    by_area, area_names = defaultdict(list), {}
    for part, entries in by_part.items():
        for area, name in (areas.get(part) or ()) if part else ():
            by_area[area].extend(entries)
            area_names[area] = name
    grouped = [
        {
            **lift(area, area_names[area], entries),
            "parts": sorted(
                p for p in by_part if p and area in {a for a, _ in areas.get(p) or ()}
            ),
        }
        for area, entries in by_area.items()
    ]
    contracts = defaultdict(lambda: {"entries": [], "sent": set()})
    data = defaultdict(lambda: {"entries": [], "kind": None, "changed": set()})
    for e in flows:
        contract = (e.get("start") or {}).get("contract")
        if contract:
            contracts[contract]["entries"].append(e)
        words = list(e.get("added") or ()) + list(e.get("removed") or ())
        if e["mark"] in ("added", "removed"):
            words += list(e.get("signature") or ())
        for word in words:
            found = element(word)
            if not found:
                continue
            kind, what_kind, what = found
            if kind in _SEND_WORDS:
                contracts[what]["entries"].append(e)
                contracts[what]["sent"].add(e["id"])
            elif what_kind in DATA_KINDS:
                data[what]["entries"].append(e)
                data[what]["kind"] = what_kind
                data[what]["changed"].add(e["id"])
        for what in e.get("reads_changed_data") or ():
            data[what]["entries"].append(e)
    contract_levels = []
    for key, held in contracts.items():
        level = lift(key, key, _unique(held["entries"]))
        if held["sent"]:
            # A flow starts or stops sending to it: who calls it changes.
            if marks_order:
                level["mark"] = "proven"
            level["senders_changed"] = sorted(held["sent"])
        contract_levels.append(level)
    data_levels = []
    for key, held in data.items():
        level = lift(key, key, _unique(held["entries"]))
        level["kind"] = held["kind"]
        if marks_order:
            level["mark"] = "proven" if held["changed"] else "look here"
        level["changed_by"] = sorted(held["changed"])
        data_levels.append(level)
    functions = defaultdict(list)
    for e in flows:
        for name in e.get("changed_code") or ():
            functions[name].append(e)
    function_levels = [lift(name, name, es) for name, es in functions.items()]
    marks = [e["mark"] for e in flows]
    return {
        "system": {
            "mark": strongest(marks, order),
            "counts": _counts(marks, order),
            "parts": len([p for p in by_part if p]),
            "flows": len(flows),
            "unchanged": changes.get("unchanged", 0),
        },
        "areas": _ordered(grouped, order),
        "parts": _ordered(parts, order),
        "contracts": _ordered(contract_levels, order),
        "data": _ordered(data_levels, order),
        "functions": _ordered(function_levels, order),
    }


def _unique(entries):
    seen, out = set(), []
    for e in entries:
        if e["id"] not in seen:
            seen.add(e["id"])
            out.append(e)
    return out


def _ordered(levels, order=MARKS):
    return sorted(
        levels,
        key=lambda x: (
            order.index(x["mark"]) if x["mark"] in order else len(order),
            x["key"] is None,
            x["key"] or "",
        ),
    )


async def read_levels(read, changes, order=MARKS):
    """``roll_up`` of ``changes`` with the parts, areas and part names read
    from the checkout ``read`` reads."""
    files = {start_file(e) for e in changes["flows"]} - {None}
    bounds = await processes(read, files)
    homes = {f: bounds.component_of.get(f) for f in files}
    parts = sorted({p for p in homes.values() if p})
    areas, names = defaultdict(list), {}
    if parts:
        for row in await read(_AREAS, parts=parts):
            areas[row["part"]].append((row["area"], row["name"]))
        for row in await read(_PART_NAMES, parts=parts):
            names[row["part"]] = row["name"]
    return roll_up(changes, homes, areas, names, order)
