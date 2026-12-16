"""The Lens: what the code at the cursor is part of, in one side pane.

Given a file and a line, the Lens finds the innermost declaration there and
answers three questions from the stored graph:

- **flow**: who calls it and what it calls (calls, interface dispatch and
  functions passed as values), each with the place of the call and the
  component the other end lives in;
- **coupling**: the contracts it touches (routes, message destinations,
  tables and columns, datastores) and the code elsewhere that touches the
  same contract. That code shares no call or import with the declaration,
  so a reader of the source alone cannot see it;
- **impact**: what depends on it up to the entry points that run it, from
  ``blast_radius`` (the same walk the agent tools answer with). The walk
  can take far longer than the rest on code many things depend on, so it is
  its own answer (``lens_impact``) and a pane shows the rest first.

A class or other container is read with its members. Nothing here is
specific to a language or framework: the relationships are the graph's own
types, and each row keeps the evidence type of the link it comes from.
"""

from ..maps.scope import CODE_LINKS, CONTRACT_WORDS, home_component
from deepthought.core.source_roles import source_roles
from ..maps.system import VIEW_FORMAT, strongest

FLOW_RELATIONS = tuple(sorted(k for k, v in CODE_LINKS.items() if v == "CALLS"))
# Rows listed per list; counts are always given.
LENS_ROWS = 50
OTHERS_PER_CONTRACT = 20
IMPACT_GROUPS = 12
IMPACT_EXAMPLES = 3


def _component(homes, file):
    home = home_component(homes.get(file, []))
    if home is None:
        return None
    return {
        "id": home["qualified_name"],
        "name": home.get("display_name") or home.get("name") or home.get("root") or "",
        "kind": home.get("kind"),
    }


def _place(row, homes, here_component):
    component = _component(homes, row.get("file"))
    out = {
        "name": row.get("name"),
        "qualified_name": row.get("id"),
        "kind": row.get("kind"),
        "file": row.get("file"),
        "line": row.get("line"),
        "component": component,
        "elsewhere": (component or {}).get("id") != (here_component or {}).get("id"),
        "test": "test" in source_roles(row.get("file")),
    }
    return out


def _flow(rows, homes, here_component):
    """Callers or callees: one entry per declaration, with every relation
    and call line that links it, strongest evidence first."""
    merged = {}
    for row in rows:
        entry = merged.get(row["other"]["id"])
        if entry is None:
            entry = merged[row["other"]["id"]] = _place(
                row["other"], homes, here_component
            ) | {"relations": [], "at": [], "evidence_counts": {}}
        relation = row["type"]
        if relation not in entry["relations"]:
            entry["relations"].append(relation)
        properties = row["properties"]
        at = properties.get("line")
        if isinstance(at, int) and at not in entry["at"]:
            entry["at"].append(at)
        evidence = properties.get("evidence_type") or "unknown"
        entry["evidence_counts"][evidence] = (
            entry["evidence_counts"].get(evidence, 0) + 1
        )
    out = []
    for entry in merged.values():
        entry["relations"].sort()
        entry["at"].sort()
        entry["evidence_type"] = strongest(entry["evidence_counts"])
        out.append(entry)
    out.sort(
        key=lambda e: (
            not e["elsewhere"],
            e["file"] or "",
            e["line"] or 0,
            e["name"] or "",
        )
    )
    return {
        "count": len(out),
        "items": out[:LENS_ROWS],
        "complete": len(out) <= LENS_ROWS,
    }


def _coupling(rows, homes, here_component):
    """One entry per contract the declaration touches, with the code
    elsewhere that touches it too."""
    contracts = {}
    for row in rows:
        contract = row["contract"]
        entry = contracts.get(contract["id"])
        if entry is None:
            entry = contracts[contract["id"]] = {
                "contract": contract,
                "here": [],
                "others": {},
            }
        role = CONTRACT_WORDS.get(row["type"], row["type"].lower().replace("_", " "))
        if role not in entry["here"]:
            entry["here"].append(role)
        other = row.get("other")
        if other is None:
            continue
        role = CONTRACT_WORDS.get(
            other["relation"], other["relation"].lower().replace("_", " ")
        )
        key = (other["id"], role)
        if key not in entry["others"]:
            entry["others"][key] = _place(other, homes, here_component) | {
                "role": role,
                "via": [],
                "evidence_counts": {},
            }
        found = entry["others"][key]
        if other.get("via") and other["via"] not in found["via"]:
            found["via"].append(other["via"])
        evidence = other.get("evidence_type") or "unknown"
        found["evidence_counts"][evidence] = (
            found["evidence_counts"].get(evidence, 0) + 1
        )
    out = []
    for entry in contracts.values():
        for other in entry["others"].values():
            other["via"].sort()
            other["evidence_type"] = strongest(other.pop("evidence_counts"))
        others = sorted(
            entry["others"].values(),
            key=lambda o: (not o["elsewhere"], o["file"] or "", o["line"] or 0),
        )
        out.append(
            {
                "contract": entry["contract"],
                "here": sorted(entry["here"]),
                "others": others[:OTHERS_PER_CONTRACT],
                "other_count": len(others),
                "other_components": len(
                    {o["component"]["id"] for o in others if o["component"]}
                    - {(here_component or {}).get("id")}
                ),
            }
        )
    out.sort(
        key=lambda e: (
            -e["other_components"],
            -e["other_count"],
            e["contract"].get("kind") or "",
            e["contract"].get("name") or "",
        )
    )
    return out


def _impact(radius):
    """The blast radius answer, cut to what a side pane shows."""
    if radius is None:
        return None
    groups = []
    for group in radius.get("groups", [])[:IMPACT_GROUPS]:
        groups.append(
            {
                "id": group.get("id"),
                "role": group.get("role"),
                "count": group.get("count"),
                "file": group.get("file"),
                "examples": [
                    {
                        key: example.get(key)
                        for key in ("entry", "line", "serves", "chain", "caught_at")
                        if example.get(key) is not None
                    }
                    for example in group.get("examples", [])[:IMPACT_EXAMPLES]
                ],
            }
        )
    completeness = radius.get("completeness", {})
    return {
        "dependents": radius.get("dependents", 0),
        "files": radius.get("files", 0),
        "entry_points": radius.get("entry_points", {}),
        "by_component": [
            {
                "id": c.get("id"),
                "dependents": c.get("dependents"),
                "entry_points": c.get("entry_points", {}),
            }
            for c in radius.get("by_component", [])
        ],
        "groups": groups,
        "groups_left_out": max(0, len(radius.get("groups", [])) - IMPACT_GROUPS),
        "crosses_contracts": radius.get("crosses_contracts", []),
        "walk": completeness.get("walk"),
        "unlinked_calls": (completeness.get("ambiguous_calls_naming_these") or 0)
        + (completeness.get("unresolved_calls_with_these_names") or 0),
    }


def lens_impact(repo_url, snapshot_id, here, radius):
    """The impact part of the Lens, answered on its own."""
    return {
        "format": VIEW_FORMAT,
        "level": "lens-impact",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "qualified_name": here.get("id"),
        "impact": _impact(radius),
    }


def assemble_lens(
    repo_url,
    snapshot_id,
    here,
    *,
    homes,
    callers=(),
    callees=(),
    contracts=(),
    members=0,
    radius=None,
    fields=(),
):
    """The Lens answer from rows already read.

    ``here``: the declaration (``id``, ``name``, ``kind``, ``file``,
    ``line``, ``end_line``). ``callers`` and ``callees``: rows with ``type``,
    ``properties`` and the ``other`` declaration. ``contracts``: rows with
    ``type`` (the declaration's relation), the ``contract`` and an ``other``
    use of it (``id``, ``name``, ``kind``, ``file``, ``line``, ``relation``,
    ``evidence_type``, and ``via`` when it uses a column of the contract's
    table) or none. ``radius``: ``blast_radius``'s entry-point answer.
    ``fields``: the declaration's fields whose values travel to other fields
    or columns (``id``, ``name``, ``line``, ``links``), to follow one.
    """
    here_component = _component(homes, here.get("file"))
    coupling = _coupling(contracts, homes, here_component)
    return {
        "format": VIEW_FORMAT,
        "level": "lens",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "here": {
            "name": here.get("name"),
            "qualified_name": here.get("id"),
            "kind": here.get("kind"),
            "file": here.get("file"),
            "line": here.get("line"),
            "end_line": here.get("end_line"),
            "members": members,
            "component": here_component,
        },
        "flow": {
            "callers": _flow(callers, homes, here_component),
            "callees": _flow(callees, homes, here_component),
        },
        "coupling": coupling,
        "fields": [dict(f) for f in fields],
        "impact": _impact(radius),
        "reading": (
            "Flow: direct callers and callees over stored call, dispatch and "
            "function-value links, other components first. Coupling: the "
            "contracts this code touches and the other code that touches the "
            "same contract, a link its source does not show. Impact: "
            "everything that depends on this code, up to the entry points "
            "that run it."
        ),
    }


# The request path: how far one walk follows a request, and how many legs a
# side pane lists.
PATH_HOPS = 4
PATH_LEGS = 12
PATH_CALL_DEPTH = 5
# Contract relations a walk follows out of a component, and the relation of
# the code that answers each on the other side.
PATH_ANSWERED_BY = {"REQUESTS": "HANDLES", "PUBLISHES": "CONSUMES"}
PATH_ENDS = ("WRITES", "WRITES_COLUMN")


def path_box(homes, file):
    """The component box a leg of the request path starts or ends at."""
    component = _component(homes, file)
    if component is None:
        return {"id": f"file:{file}", "name": file or "?", "kind": "file"}
    return component


def path_legs(rows):
    """One code's outgoing legs from a walk's rows, in call order.

    ``rows``: the contracts the code (or code it calls in its own component)
    requests, publishes to or writes, each with ``calls`` (the line of each
    call on the way there, then of the request: call order), ``file``, ``line``, ``type``, the ``contract`` and an answering
    ``handler`` or none. A contract appears once, with every handler found.
    """
    legs = {}
    order = sorted(
        rows,
        key=lambda r: (
            r.get("calls") or [],
            r.get("file") or "",
            r.get("line") or 0,
            r["contract"].get("name") or "",
        ),
    )
    for row in order:
        key = (row["type"] in PATH_ENDS, row["contract"]["id"])
        leg = legs.get(key)
        if leg is None:
            leg = legs[key] = {
                "relation": row["type"],
                "contract": row["contract"],
                "from_file": row.get("file"),
                "from_line": row.get("line"),
                "handlers": [],
            }
        handler = row.get("handler")
        if handler and handler["id"] not in {h["id"] for h in leg["handlers"]}:
            leg["handlers"].append(handler)
    for leg in legs.values():
        leg["handlers"].sort(key=lambda h: (h.get("file") or "", h.get("line") or 0))
    return list(legs.values())


def assemble_request_path(repo_url, snapshot_id, here, start, legs, left_out):
    """The request path answer: numbered legs from the code at the cursor,
    each from one box to the next (a component, or the store written)."""
    return {
        "format": VIEW_FORMAT,
        "level": "request-path",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "here": {
            "name": here.get("name"),
            "qualified_name": here.get("id"),
            "kind": here.get("kind"),
            "file": here.get("file"),
            "line": here.get("line"),
        },
        "start": start,
        "legs": legs,
        "left_out": left_out,
        "reading": (
            "Each leg is a request sent, a message published or a store "
            "written by this code or code it calls in its own component, in "
            "call order; a request is followed into the code that handles it "
            "and on from there, depth first."
        ),
    }
