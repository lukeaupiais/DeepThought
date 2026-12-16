"""What a change does to the system's flows: a plan's checkout against the
snapshot it sits on, flow by flow.

Both checkouts are read as flow cards (``flows.flow_cards``) and each flow is
matched by its id (its contract, or the file and name of code nothing calls).
A flow gets the strongest mark that applies:

- ``proven``: its signature differs, so what it reads, checks, writes, sends
  or answers changes; the elements added and removed are listed;
- ``blind``: its signature is the same, but it runs changed code and holds
  calls nothing linked, so the graph cannot show all the changed code does;
- ``look here``: its signature is the same and it runs changed code, a
  flow whose signature changed writes data it reads, or such a flow starts
  or stops sending to the contract it serves;
- ``added`` / ``removed``: the flow exists in one checkout only.

Flows that run no changed code and share no changed data are left out and
counted. Nothing here knows a language or a framework: the marks come from
the signatures and from which declarations a change touches (a plan layer's
copies, new nodes and tombstones).
"""

from __future__ import annotations

from .flows import flow_cards, signature

MARKS = ("proven", "added", "removed", "blind", "look here")

_NAMES = (
    "MATCH (n) WHERE elementId(n) IN $ids "
    "AND ($keys IS NULL OR n.qualified_name IN $keys) "
    "RETURN elementId(n) AS id, n.qualified_name AS key, "
    "coalesce(n.name, n.qualified_name) AS name"
)


async def _names(read, ids, keys=None):
    """``{element id: (key, name)}`` of the nodes ``ids`` names, only
    those whose key is in ``keys`` when it is given."""
    found = {}
    ids = sorted(ids)
    keys = sorted(keys) if keys is not None else None
    for at in range(0, len(ids), 500):
        for row in await read(_NAMES, ids=ids[at : at + 500], keys=keys):
            found[row["id"]] = (row["key"], row["name"])
    return found


def _written(card):
    return {e["what"] for e in card["writes"]}


def _sent(card):
    return {e["what"] for e in card["sends"]}


def _read(card):
    return {e["what"] for e in card["reads"]} | {e["what"] for e in card["checks"]}


def compare(base, plan, base_changed, plan_changed):
    """The flows a change reaches, marked (see the module).

    ``base``, ``plan``: ``flow_cards`` results with ``nodes``;
    ``base_changed`` / ``plan_changed``: ``{element id: (key, name)}``,
    in each checkout, of the declarations the change touches. A declaration
    the plan copies has an id in each checkout and is counted once."""
    before = {c["id"]: c for c in base["flows"]}
    after = {c["id"]: c for c in plan["flows"]}
    out = []
    changed_writes, changed_sends = set(), set()
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        card = new or old
        runs = (
            {plan_changed[n] for n in new["nodes"] if n in plan_changed}
            if new
            else set()
        )
        if old:
            runs |= {base_changed[n] for n in old["nodes"] if n in base_changed}
        entry = {
            "flow": card["flow"],
            "id": key,
            "start": card["start"],
            "changed_code": sorted(name for _, name in runs),
        }
        if old is None or new is None:
            entry["mark"] = "added" if old is None else "removed"
            entry["signature"] = sorted(signature(card))
            out.append(entry)
            changed_writes |= _written(card)
            changed_sends |= _sent(card)
            continue
        was, now = signature(old), signature(new)
        if was != now:
            entry["mark"] = "proven"
            entry["added"] = sorted(now - was)
            entry["removed"] = sorted(was - now)
            changed_writes |= _written(old) | _written(new)
            changed_sends |= _sent(old) ^ _sent(new)
        elif runs:
            entry["mark"] = "blind" if new["blind"] else "look here"
        else:
            entry["mark"] = None
        if new["blind"] and entry["mark"]:
            entry["blind"] = len(new["blind"])
        out.append(entry)
    # Same signature, no changed code, but it reads data a changed flow
    # writes: the values it reads may change.
    for entry in out:
        if entry["mark"] is None:
            card = after.get(entry["id"]) or before.get(entry["id"])
            shared = sorted(_read(card) & changed_writes)
            if shared:
                entry["mark"] = "look here"
                entry["reads_changed_data"] = shared
            # It serves a contract a changed flow starts or stops sending
            # to: what triggers it changes.
            if card["start"].get("contract") in changed_sends:
                entry["mark"] = "look here"
                entry["trigger_changed"] = card["start"]["contract"]
    marked = [e for e in out if e["mark"]]
    marked.sort(key=lambda e: (MARKS.index(e["mark"]), e["flow"] or "", e["id"]))
    return {
        "flows": marked,
        "counts": {m: sum(1 for e in marked if e["mark"] == m) for m in MARKS},
        "unchanged": len(out) - len(marked),
    }


async def flow_changes(base_read, plan_read, touched, visible, **options):
    """``compare`` of the flows ``plan_read`` (a plan layer's checkout)
    and ``base_read`` (the snapshot it sits on) read. ``touched``: the
    keys (qualified names) the layer changes, adds or deletes; ``visible``:
    the element ids of the layer's own nodes (``checkout_cypher``
    parameters ``__dt_touched`` and ``__dt_visible``)."""
    base = await flow_cards(base_read, keep_nodes=True, **options)
    plan = await flow_cards(plan_read, keep_nodes=True, **options)
    base_nodes = {n for c in base["flows"] for n in c["nodes"]}
    base_changed = await _names(base_read, base_nodes, touched)
    plan_nodes = {n for c in plan["flows"] for n in c["nodes"]} & set(visible)
    plan_changed = await _names(plan_read, plan_nodes)
    return compare(base, plan, base_changed, plan_changed)
