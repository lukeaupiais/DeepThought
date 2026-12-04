"""The data-flow view: which components write, read, publish, consume, serve
and call each contract, drawn so arrows follow the data.

The service map shows that two components are coupled; this view shows
through what. Boxes are components and the contracts their code touches
(tables, message destinations, datastores, routes). Lines follow the flow:

- writing, publishing, declaring or mapping a contract: component -> contract;
- reading or consuming it: contract -> component;
- requesting a route: component -> route; handling it: route -> component.

A column is drawn as its table. A contract only one component touches is
kept, and marked unshared, so a viewer can hide it. When one component
touches more than ``FOLD_OVER`` unshared contracts of one kind (a service
with its own hundred tables), they are drawn as one box for that component
and kind; the lines to it name every contract behind it. Lines come only from
stored links from code to contract nodes, with their evidence; the role
names are the graph's own relationship types, nothing here is specific to a
language, framework or datastore.
"""

from .scope_view import home_component
from .system_view import VIEW_FORMAT, line_id, strongest

# Relationship -> (kind of line, whether data flows into the contract).
ROLES = {
    "WRITES": ("WRITES", True),
    "WRITES_COLUMN": ("WRITES", True),
    "PUBLISHES": ("PUBLISHES", True),
    "DECLARES": ("DEFINES", True),
    "MAPS_TO": ("DEFINES", True),
    "MAPS_COLUMN": ("DEFINES", True),
    "REQUESTS": ("REQUESTS", True),
    "READS": ("READS", False),
    "READS_COLUMN": ("READS", False),
    "CONSUMES": ("CONSUMES", False),
    "HANDLES": ("HANDLES", False),
    "USES_DATASTORE": ("USES", True),
}
WORDS = {
    "WRITES": "writes",
    "PUBLISHES": "publishes to",
    "DEFINES": "defines",
    "REQUESTS": "requests",
    "READS": "is read by",
    "CONSUMES": "is consumed by",
    "HANDLES": "is handled by",
    "USES": "uses",
}
# What the code does, for one link read from its code end.
CODE_WORDS = {
    "WRITES": "writes",
    "PUBLISHES": "publishes to",
    "DEFINES": "defines",
    "REQUESTS": "requests",
    "READS": "reads",
    "CONSUMES": "consumes",
    "HANDLES": "handles",
    "USES": "uses",
}
LINKS_PER_LINE = 200
FOLD_OVER = 8


def _homes_of(links, homes):
    """Each link's component (or None) and the contract box it touches."""
    for link in links:
        home = home_component(homes.get(link["source"].get("file"), []))
        contract = link["contract"]
        yield link, home, contract.get("owner") or contract


def _folds(links, homes):
    """Contract id -> the box it is folded into, for unshared contracts of
    a component that has more than FOLD_OVER of one kind."""
    users, kinds = {}, {}
    for link, home, owner in _homes_of(links, homes):
        if home is None or link["type"] not in ROLES:
            continue
        users.setdefault(owner["id"], set()).add(home["qualified_name"])
        kinds[owner["id"]] = owner.get("kind") or "contract"
    groups = {}
    for contract_id, components in users.items():
        if len(components) == 1:
            (component,) = components
            groups.setdefault((component, kinds[contract_id]), []).append(contract_id)
    folds = {}
    for (component, kind), members in groups.items():
        if len(members) > FOLD_OVER:
            for contract_id in members:
                folds[contract_id] = (f"fold:{component}:{kind}", kind, len(members))
    return folds


def assemble_data_map(repo_url, snapshot_id, links, homes, keep_links_of=None):
    """Build the data-flow view from rows already read.

    ``links``: dicts with ``type``, ``properties``, a code ``source``
    (``id``, ``file``, ``name``, ``line``) and a ``contract`` (``id``,
    ``name``, ``kind``, and the ``owner`` table of a column, if any).
    ``homes``: file path -> the components it is part of.
    ``keep_links_of``: a line id whose links are kept in full (evidence).
    """
    boxes, lines, kept = {}, {}, []
    touched = {}
    left_out = 0
    folds = _folds(links, homes)
    for link in links:
        role = ROLES.get(link["type"])
        source = link["source"]
        home = home_component(homes.get(source.get("file"), []))
        if role is None or home is None:
            left_out += 1
            continue
        kind, into = role
        contract = link["contract"]
        owner = contract.get("owner") or contract
        component_id = home["qualified_name"]
        boxes.setdefault(
            component_id,
            {
                "id": component_id,
                "name": home.get("display_name")
                or home.get("name")
                or home.get("root")
                or "",
                "kind": home.get("kind") or "component",
                "group": "component",
                "root": home.get("root"),
                "manifest": home.get("manifest"),
                "files": 0,
                "shared_name": False,
                "open": {"component": component_id},
            },
        )
        fold = folds.get(owner["id"])
        box_id = fold[0] if fold else owner["id"]
        box = boxes.setdefault(
            box_id,
            {
                "id": box_id,
                "name": owner.get("name") or owner["id"],
                "kind": owner.get("kind") or "contract",
                "group": "contract",
                "root": None,
                "manifest": None,
                "files": 0,
                "shared_name": False,
            },
        )
        if fold:
            box["name"] = f"only {boxes[component_id]['name']} uses"
            box["contracts"] = fold[2]
        touched.setdefault(box_id, set()).add(component_id)
        start, end = (component_id, box_id) if into else (box_id, component_id)
        key = (kind, start, end)
        line = lines.get(key)
        if line is None:
            line = lines[key] = {
                "id": line_id("DATA:" + kind, start, end),
                "from": start,
                "to": end,
                "kind": kind,
                "reads_as": WORDS[kind],
                "links": 0,
                "evidence_counts": {},
                "rules": [],
                "contracts": [],
                "relationships": {},
            }
        properties = link["properties"]
        evidence = properties.get("evidence_type") or "unknown"
        line["links"] += 1
        line["evidence_counts"][evidence] = line["evidence_counts"].get(evidence, 0) + 1
        line["relationships"][link["type"]] = (
            line["relationships"].get(link["type"], 0) + 1
        )
        rule = properties.get("rule_id")
        if rule and rule not in line["rules"]:
            line["rules"].append(rule)
        if contract["id"] not in {c["id"] for c in line["contracts"]}:
            line["contracts"].append(
                {
                    "id": contract["id"],
                    "name": contract.get("name") or contract["id"],
                    "kind": contract.get("kind") or "contract",
                }
            )
        if keep_links_of is not None and line["id"] == keep_links_of:
            kept.append(
                {
                    "relationship": link["type"],
                    "reads_as": CODE_WORDS[kind],
                    "evidence_type": evidence,
                    "rule_id": rule,
                    "at": properties.get("line") or source.get("line"),
                    "source": {
                        "name": source.get("name"),
                        "file": source.get("file"),
                        "line": source.get("line"),
                        "kind": source.get("kind"),
                    },
                    "target": {
                        "name": contract.get("name"),
                        "file": contract.get("file"),
                        "line": contract.get("line"),
                        "kind": contract.get("kind"),
                    },
                }
            )
    for box in boxes.values():
        if box["group"] == "contract":
            box["components"] = len(touched.get(box["id"], ()))
            box["shared"] = box["components"] > 1
    ordered = []
    for key in sorted(lines):
        line = lines[key]
        line["evidence_type"] = strongest(line["evidence_counts"])
        line["rules"].sort()
        line["contracts"].sort(key=lambda c: (c["kind"], c["name"], c["id"]))
        ordered.append(line)
    drawn = sorted(
        boxes.values(),
        key=lambda b: (b["group"] != "component", b["kind"], b["name"], b["id"]),
    )
    named = {}
    for box in drawn:
        named[(box["name"], box["kind"])] = named.get((box["name"], box["kind"]), 0) + 1
    for box in drawn:
        box["shared_name"] = named[(box["name"], box["kind"])] > 1
    if keep_links_of is not None:
        line = next((x for x in ordered if x["id"] == keep_links_of), None)
        if line is None:
            raise ValueError("no such line in this view")
        kept.sort(
            key=lambda k: (
                k["source"]["file"] or "",
                k["at"] or 0,
                k["target"]["name"] or "",
            )
        )
        return {
            "format": VIEW_FORMAT,
            "level": "inside-evidence",
            "repo_url": repo_url,
            "snapshot_id": snapshot_id,
            "line": {
                key: line[key]
                for key in (
                    "id",
                    "from",
                    "to",
                    "kind",
                    "reads_as",
                    "links",
                    "relationships",
                )
            },
            "links": kept[:LINKS_PER_LINE],
            "total": len(kept),
            "complete": len(kept) <= LINKS_PER_LINE,
            "status": "succeeded",
        }
    contracts = [b for b in drawn if b["group"] == "contract"]
    return {
        "format": VIEW_FORMAT,
        "level": "data",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "boxes": drawn,
        "lines": ordered,
        "summary": {
            "boxes": len(drawn),
            "lines": len(ordered),
            "links": sum(line["links"] for line in ordered),
            "contracts": len(contracts),
            "shared_contracts": sum(1 for b in contracts if b["shared"]),
            "unconnected_boxes": 0,
            "links_left_out": left_out,
        },
        "complete": True,
        "reading": (
            "Components and the contracts their code touches: tables, message "
            "destinations, datastores and routes. Arrows follow the data: "
            "into a contract where code writes, publishes or calls it, out of "
            "it where code reads, consumes or handles it. Columns are drawn "
            "as their tables. Links from code in no component are left out."
        ),
    }
