"""The pane's picture: the whole system on one map, with the plan on it.

Nodes are the parts that run (deploy units folded into the package they run,
as every drawn view does) and the data between them (tables, message
destinations, datastores). Lines follow the data: from the part that writes or
publishes into a table or a topic, and from there to the parts that read it.
A route or a method one part serves and another calls is a line between the
two parts. Every line comes from stored links in code.

A plan colours it: a part or a table a step changes, with what the step says;
the places no step or decision covers yet; what is new; and each decision with
the parts it is about. A small system is drawn whole, so the picture stays put
as the plan grows. A large one shows what the plan and the current step touch
and what is next to it, and counts the rest.

Nothing here knows a language, a framework or a naming convention.
"""

from collections import OrderedDict

from deepthought.planning.overlay import new_file

from ..maps.architecture import short_name
from ..maps.data import ROLES
from ..maps.scope import home_component

# Up to this many nodes a system is drawn whole.
WHOLE = 40
# The most nodes drawn of a larger one.
MOST = 28
# Contracts that are a request between two parts, not data at rest: drawn as a
# line from the caller to the part serving it.
_REQUEST_KINDS = {"REQUESTS", "HANDLES"}
CHANGES_PER_PART = 40


def base_picture(boxes, fold, links, homes):
    """The system without a plan: every node and line there is to draw, and
    where each file and contract is drawn (``parts``, ``contracts``)."""
    parts = {}
    for file, held in homes.items():
        home = home_component(held)
        if home is None:
            continue
        box = fold.get(home["qualified_name"], home["qualified_name"])
        parts[file] = box

    nodes, contracts, lines = OrderedDict(), {}, {}
    serves, asks, declares = {}, {}, {}

    def part(box_id):
        box = boxes.get(box_id) or {"id": box_id, "name": box_id}
        nodes.setdefault(
            box_id,
            {"id": box_id, "name": short_name(box), "group": "part"},
        )
        return box_id

    def line(kind, start, end, label=None):
        held = lines.setdefault((start, end), {"kinds": set(), "labels": set()})
        held["kinds"].add(kind)
        if label:
            held["labels"].add(label)

    for link in links:
        role = ROLES.get(link["type"])
        box = parts.get(link["source"].get("file"))
        if role is not None and role[0] == "DEFINES":
            contract = link["contract"].get("owner") or link["contract"]
            declares.setdefault(link["source"].get("file"), []).append(contract["id"])
        if role is None or box is None:
            continue
        kind, into = role
        contract = link["contract"].get("owner") or link["contract"]
        contracts.setdefault(link["contract"]["id"], contract["id"])
        if kind in _REQUEST_KINDS:
            side = serves if kind == "HANDLES" else asks
            side.setdefault(contract["id"], {"name": contract.get("name"), "by": set()})
            side[contract["id"]]["by"].add(part(box))
            continue
        if kind == "DEFINES":
            # Where a table is declared is not who uses it.
            continue
        contracts[contract["id"]] = contract["id"]
        nodes.setdefault(
            contract["id"],
            {
                "id": contract["id"],
                "name": contract.get("name") or contract["id"],
                "group": "data",
                "kind": contract.get("kind"),
            },
        )
        start, end = (
            (part(box), contract["id"]) if into else (contract["id"], part(box))
        )
        line(kind, start, end)
    for contract_id, asked in asks.items():
        for caller in asked["by"]:
            for server in (serves.get(contract_id) or {"by": ()})["by"]:
                if caller != server:
                    line("REQUESTS", caller, server, asked["name"])
    # A request to a contract is drawn at the part serving it.
    for contract_id, served in serves.items():
        if len(served["by"]) == 1:
            contracts[contract_id] = next(iter(served["by"]))
        else:
            contracts.pop(contract_id, None)
    for contract_id in asks:
        if contract_id not in serves:
            contracts.pop(contract_id, None)
    drawn = [
        {
            "id": f"{start}|{end}",
            "from": start,
            "to": end,
            "kinds": sorted(held["kinds"]),
            "labels": sorted(held["labels"]),
        }
        for (start, end), held in sorted(lines.items())
    ]
    return {
        "nodes": nodes,
        "lines": drawn,
        "parts": parts,
        "contracts": contracts,
        "declares": {
            file: list(dict.fromkeys(c for c in held if c in nodes))
            for file, held in declares.items()
        },
        "boxes": boxes,
        "fold": fold,
    }


def _tail(reason):
    """A layer's reason without the engine's own words around the note:
    ``step e4: sent once per parcel; planned`` says ``sent once per parcel``."""
    text = (reason or "").strip()
    if text.startswith("step ") and ": " in text:
        text = text.split(": ", 1)[1]
    return text.removesuffix("; planned").strip()


def step_notes(export):
    """Step id -> what the agent said about it."""
    return {
        s.get("id"): (s.get("note") or "").strip() for s in export.get("steps") or ()
    }


def step_id(reason):
    """The step a layer node's reason names (``step e4: ...``), or None."""
    words = (reason or "").split(":", 1)[0].split()
    return words[1] if len(words) == 2 and words[0] == "step" else None


def beside(parts, path):
    """The part holding the files nearest a new file at ``path``: the one
    part of its folder, else of the folder above; None when several are."""
    folder = path.rpartition("/")[0]
    while folder:
        held = {box for file, box in parts.items() if file.startswith(folder + "/")}
        if held:
            return next(iter(held)) if len(held) == 1 else None
        folder = folder.rpartition("/")[0]
    return None


def _new_node_kind(step):
    """What an added thing is drawn as when no part holds it."""
    return (step or {}).get("kind") or "new"


def plan_marks(base, export, homes, *, done=()):
    """What the plan says on each node: ``(marks, decisions, added)``.

    ``homes`` gives the components of the files the plan names; ``done`` the
    ids of steps the working copy already carries out."""
    done = set(done)
    parts = dict(base["parts"])
    for file, held in homes.items():
        home = home_component(held)
        if home is not None:
            box = base["fold"].get(home["qualified_name"], home["qualified_name"])
            parts.setdefault(file, box)
    notes = step_notes(export)
    steps = {s.get("id"): s for s in export.get("steps") or ()}
    marks, added = OrderedDict(), []

    def mark(node):
        return marks.setdefault(node, {"changes": [], "open": []})

    for n in (export.get("layer") or {}).get("nodes") or ():
        role = n.get("role")
        if role not in ("changed", "added", "deleted"):
            continue
        if (
            role == "changed"
            and not n.get("change")
            and n.get("verdict")
            not in (
                None,
                "change",
            )
        ):
            continue
        ident = step_id(n.get("reason"))
        change = {
            "name": n.get("name") or n["key"],
            "role": role,
            "step": ident,
            "note": notes.get(ident) or _tail(n.get("reason")) or None,
            "file": n.get("file"),
            "line": n.get("line"),
            "done": ident in done if ident else False,
        }
        node = base["contracts"].get(n["key"]) or parts.get(n.get("file"))
        path = new_file(steps.get(ident) or {}) if role == "added" else None
        if node is None and path:
            change["file"] = path
            node = beside(parts, path)
        if node is None:
            # Nothing drawn holds it: a new table or service is a node of its
            # own; a change to something not drawn is only counted.
            if role != "added":
                node = None
            else:
                node = f"new:{change['name']}"
                added.append(
                    {
                        "id": node,
                        "name": change["name"],
                        "group": "data" if n.get("file") else "part",
                        "kind": _new_node_kind(steps.get(ident)),
                        "new": True,
                    }
                )
        mark(node)["changes"].append(change)

    said = OrderedDict()
    for p in export.get("places") or ():
        node = parts.get(p.get("file"))
        place = {
            "name": _short(p.get("name")),
            "file": p.get("file"),
            "line": p.get("line"),
        }
        if p.get("open"):
            mark(node)["open"].append(place | {"why": p.get("how") or None})
        elif p.get("decided") and (p.get("reason") or "").strip():
            held = said.setdefault(p["reason"].strip(), {"places": [], "about": []})
            held["places"].append(place)
            if node and node not in held["about"]:
                held["about"].append(node)
    decisions = [
        {"id": f"decision:{i}", "text": text, **held}
        for i, (text, held) in enumerate(said.items(), 1)
    ]
    return marks, decisions, added


def _short(name):
    from .session import short

    return short(name) if name else None


def _cut(nodes, lines, focus, looking=frozenset()):
    """The nodes drawn of a large system: those the plan is about (``focus``)
    and what is next to them, or the busiest without a plan; always with the
    ones the agent looked at."""
    if len(nodes) <= WHOLE:
        return set(nodes)
    degree, near = dict.fromkeys(nodes, 0), dict.fromkeys(nodes, 0)
    for line in lines:
        for one, other in ((line["from"], line["to"]), (line["to"], line["from"])):
            degree[one] += 1
            near[one] += other in focus
    ranked = sorted(nodes, key=lambda n: (n not in focus, -near[n], -degree[n], n))
    if focus:
        ranked = [n for n in ranked if n in focus or near[n]]
    return set(ranked[: max(MOST, len(focus & set(nodes)))]) | (looking & set(nodes))


def assemble(base, export=None, homes=None, *, done=(), looking=()):
    """The picture as the page draws it."""
    nodes, lines = dict(base["nodes"]), list(base["lines"])
    marks, decisions = OrderedDict(), []
    if export is not None:
        marks, decisions, added = plan_marks(base, export, homes or {}, done=done)
        for node in added:
            nodes.setdefault(node["id"], node)
        for node in marks:
            if node is not None and node not in nodes:
                box = base["boxes"].get(node) or {"name": node}
                nodes[node] = {"id": node, "name": short_name(box), "group": "part"}
    for node in looking:
        if node not in nodes and node in base["boxes"]:
            box = base["boxes"][node]
            nodes[node] = {"id": node, "name": short_name(box), "group": "part"}
    shown = _cut(nodes, lines, {n for n in marks if n}, frozenset(looking))
    out = []
    for node_id in sorted(
        shown, key=lambda n: (nodes[n]["group"], nodes[n]["name"], n)
    ):
        held = marks.get(node_id) or {"changes": [], "open": []}
        changes = held["changes"]
        out.append(
            {
                **nodes[node_id],
                "changes": changes[:CHANGES_PER_PART],
                "open": held["open"],
                "done": bool(changes) and all(c["done"] for c in changes),
            }
        )
    everywhere = [c for held in marks.values() for c in held["changes"]]
    elsewhere = marks.get(None) or {"changes": [], "open": []}
    steps = (export or {}).get("steps") or []
    return {
        "nodes": out,
        "lines": [x for x in lines if x["from"] in shown and x["to"] in shown],
        "decisions": decisions,
        "elsewhere": elsewhere,
        "hidden": len(nodes) - len(shown),
        "plan": None
        if export is None
        else {
            "id": export.get("plan"),
            "title": export.get("intent"),
            "steps": len(steps),
            "written": len({s.get("id") for s in steps} & set(done)),
            "changes": len(everywhere),
            "open": sum(len(held["open"]) for held in marks.values()),
        },
    }
