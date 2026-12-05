"""The drawn architecture: a system's runnable parts in layers and areas.

The service map draws every component and every stored link between them.
People draw a system differently (see docs/viewer-levels.md): a few named
areas, stacked in layers from the clients down to the data, with one line
per pair of boxes that says what flows along it. This module turns the
service map's boxes and lines, plus the contract roles of the code inside
each component, into that drawing, at two levels:

- ``system``: one box per area, lines between areas;
- ``area``: the boxes of one area, plus the boxes outside it that they talk
  to (marked ``outside``), with the lines between them.

Every step reads facts the analysis tools write for any language:

1. **Runnable boxes.** A deploy unit that deploys one package is drawn as
   that package ("runs as" the unit). A deploy unit that deploys no code of
   the repository runs an image from elsewhere: a database, a queue, a proxy.
   A package with no runtime link and no contract role only builds into
   others; it is listed, not drawn. Manifest dependencies and deploy links
   are left to the service map.
2. **Layers** from contract roles: a box that requests routes or methods but
   serves none is a client; one that serves requests no other server makes
   is an entry point; one serving requests of other servers is a service;
   one that consumes messages and serves no requests is background work;
   a deploy unit running an outside image is data and infrastructure. A box
   with runtime links but no role is drawn with the services and says so.
3. **Areas** from declared structure: the folders the boxes live in, split
   until no area holds more than ``AREA_MAX`` boxes while a deeper folder
   still tells them apart; deploy units running outside images form their
   own area. A system of at most ``ONE_PICTURE`` boxes is one area.
4. **Lines**: one per pair of boxes and direction, with what flows along it
   in words and counts (``calls · 3 HTTP routes``). Requests point from the
   caller to the server; messages and shared data point the way the data
   goes, from the writer to the reader.

Nothing here reads a name: boxes, roles and folders come from the stored
graph, and ties are broken by sorting ids, so a graph always gives the same
drawing.
"""

from collections import Counter

from .system_view import VIEW_FORMAT, line_id

# Contract kinds by what flows through them.
REQUEST_KINDS = ("GraphqlField", "GrpcMethod", "HttpRoute", "JsonRpcMethod")
MESSAGE_KINDS = ("MessageDestination",)
DATA_KINDS = ("Datastore", "DbColumn", "DbTable")
# Relationship types from code to a contract, by the side of it they are on.
SERVES = ("HANDLES",)
REQUESTS = ("REQUESTS",)
CONSUMES = ("CONSUMES",)
PUBLISHES = ("PUBLISHES",)
DATA_ROLES = (
    "READS",
    "READS_COLUMN",
    "WRITES",
    "WRITES_COLUMN",
    "USES_DATASTORE",
)
ROLE_TYPES = tuple(
    sorted(set(SERVES + REQUESTS + CONSUMES + PUBLISHES + DATA_ROLES))
)

# Layers, top to bottom.
LAYERS = ("clients", "entry", "services", "background", "data")
LAYER_WORDS = {
    "clients": "People and clients",
    "entry": "Entry points",
    "services": "Services",
    "background": "Background work",
    "data": "Data and infrastructure",
}
# The most boxes an area holds while a deeper folder still splits it.
AREA_MAX = 12
# A system this small is drawn as one picture.
ONE_PICTURE = 15
MAX_DEPTH = 6
INFRASTRUCTURE_AREA = "area:infrastructure"
DEPLOYMENT_KINDS = ("compose_service", "k8s_workload", "k8s_service")


def _kind_class(kind):
    if kind in REQUEST_KINDS:
        return "request"
    if kind in MESSAGE_KINDS:
        return "message"
    if kind in DATA_KINDS:
        return "data"
    return None


def _plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


KIND_NOUNS = {
    "HttpRoute": ("HTTP route", "HTTP routes"),
    "GrpcMethod": ("gRPC method", "gRPC methods"),
    "JsonRpcMethod": ("JSON-RPC method", "JSON-RPC methods"),
    "GraphqlField": ("GraphQL field", "GraphQL fields"),
    "MessageDestination": ("message destination", "message destinations"),
    "DbTable": ("table", "tables"),
    "DbColumn": ("column", "columns"),
    "Datastore": ("datastore", "datastores"),
}


def _noun(kind, n):
    one, many = KIND_NOUNS.get(kind, (kind, kind + "s"))
    return f"{n} {one if n == 1 else many}"


def _folder(box):
    if box.get("root") not in (None, ""):
        return [p for p in box["root"].split("/") if p]
    if box.get("root") == "":
        return []
    manifest = box.get("manifest") or ""
    return [p for p in manifest.split("/") if p][:-1]


def runnable(service_map):
    """Fold deploy units into what they deploy.

    Returns (boxes by id, fold: drawn id of every service-map box,
    runs_as: drawn id -> deploy unit names, built_in: ids only built into
    others or not drawn)."""
    boxes = {b["id"]: dict(b) for b in service_map["boxes"]}
    deploys = {}
    selects = {}
    for line in service_map["lines"]:
        if line["kind"] == "DEPLOYS":
            deploys.setdefault(line["from"], set()).add(line["to"])
        elif line["kind"] == "SELECTS":
            selects.setdefault(line["from"], set()).add(line["to"])
    fold = {}

    def target(unit, seen=()):
        if unit in fold:
            return fold[unit]
        if unit in seen:
            return unit
        deployed = deploys.get(unit, set())
        if len(deployed) == 1:
            return next(iter(deployed))
        selected = selects.get(unit, set())
        if not deployed and len(selected) == 1:
            return target(next(iter(selected)), seen + (unit,))
        return unit

    for box_id in sorted(boxes):
        fold[box_id] = target(box_id)
    runs_as = {}
    for box_id, drawn in fold.items():
        if drawn != box_id:
            unit = boxes[box_id]
            runs_as.setdefault(drawn, []).append(
                {"id": box_id, "name": unit.get("name"), "kind": unit.get("kind")}
            )
    for units in runs_as.values():
        units.sort(key=lambda u: (u["kind"] or "", u["name"] or "", u["id"]))
    return boxes, fold, runs_as


def _roles(role_rows, fold):
    """Per drawn box: Counter of (side, contract kind) and the contracts."""
    roles = {}
    for row in role_rows:
        box = fold.get(row["component"], row["component"])
        relation, kind = row["relation"], row["kind"]
        cls = _kind_class(kind)
        if cls is None:
            continue
        if relation in SERVES and cls == "request":
            side = "serves"
        elif relation in REQUESTS and cls == "request":
            side = "requests"
        elif relation in CONSUMES and cls == "message":
            side = "consumes"
        elif relation in PUBLISHES and cls == "message":
            side = "publishes"
        elif relation in DATA_ROLES and cls == "data":
            side = "data"
        else:
            continue
        entry = roles.setdefault(box, {})
        entry.setdefault(side, {}).setdefault(kind, set()).add(row["contract"])
    return roles


def _role_words(sides):
    parts = []
    for side, verb in (
        ("serves", "serves"),
        ("requests", "requests"),
        ("consumes", "consumes"),
        ("publishes", "publishes to"),
        ("data", "reads or writes"),
    ):
        kinds = sides.get(side, {})
        if kinds:
            nouns = ", ".join(
                _noun(kind, len(contracts)) for kind, contracts in sorted(kinds.items())
            )
            parts.append(f"{verb} {nouns}")
    return "; ".join(parts)


def _runtime_lines(service_map, fold, boxes):
    """Service-map links between drawn boxes, turned the way things flow.

    Returns {(from, to): {"parts": {(verb, kind): set(names)}, "links": n,
    "members": [line ids], "kinds": set()}} and the count of links inside
    one drawn box."""
    pairs = {}
    inside = 0
    for line in service_map["lines"]:
        kind = line["kind"]
        if kind in ("REQUIRES", "DEPLOYS"):
            continue
        a, b = fold.get(line["from"], line["from"]), fold.get(line["to"], line["to"])
        if a == b:
            inside += line["links"]
            continue
        if kind == "USES_CONTRACT_OF":
            by_class = {}
            for contract in line["contracts"] or [{"kind": "contract", "name": None, "id": line["id"]}]:
                cls = _kind_class(contract["kind"]) or "other"
                by_class.setdefault(cls, []).append(contract)
            for cls, contracts in sorted(by_class.items()):
                # The line runs from the user of a contract to its provider:
                # requests keep that way, data and messages flow back.
                src, dst = (a, b) if cls in ("request", "other") else (b, a)
                verb = {
                    "request": "calls",
                    "message": "sends",
                    "data": "shares",
                    "other": "uses",
                }[cls]
                entry = pairs.setdefault(
                    (src, dst), {"parts": {}, "links": 0, "members": [], "kinds": set()}
                )
                for contract in contracts:
                    entry["parts"].setdefault((verb, contract["kind"]), set()).add(
                        contract.get("name") or contract.get("id")
                    )
                entry["links"] += line["links"]
                entry["members"].append(line["id"])
                entry["kinds"].add(kind)
        else:
            verb = {"CONNECTS_TO": "connects to", "SELECTS": "routes to"}.get(
                kind, kind.lower().replace("_", " ")
            )
            entry = pairs.setdefault(
                (a, b), {"parts": {}, "links": 0, "members": [], "kinds": set()}
            )
            entry["parts"].setdefault((verb, None), set())
            entry["links"] += line["links"]
            entry["members"].append(line["id"])
            entry["kinds"].add(kind)
    return pairs, inside


def _label(parts):
    """``calls · 3 HTTP routes``, or the one contract's name."""
    words = []
    for (verb, kind), names in sorted(parts.items(), key=lambda p: (p[0][0], p[0][1] or "")):
        if kind is None:
            words.append(verb)
        elif len(names) == 1:
            words.append(f"{verb} · {next(iter(names))}")
        else:
            words.append(f"{verb} · {_noun(kind, len(names))}")
    return "; ".join(words)


def _layers(drawn, roles, pairs, boxes):
    """Each drawn box's layer and the reason for it."""
    requested_by = {}
    for (src, dst), entry in pairs.items():
        if any(verb == "calls" for verb, _ in entry["parts"]):
            requested_by.setdefault(dst, set()).add(src)
    linked = {box for pair in pairs for box in pair}
    out = {}
    first = {}
    for box_id in drawn:
        sides = roles.get(box_id, {})
        box = boxes[box_id]
        if not sides:
            if box.get("kind") in DEPLOYMENT_KINDS and box_id not in roles:
                first[box_id] = ("data", "runs an image built outside this repository", True)
            elif box_id in linked:
                first[box_id] = ("services", "linked at run time, no contract role found", False)
            else:
                first[box_id] = (None, "builds into other packages; no runtime link", True)
            continue
        reason = _role_words(sides)
        if sides.get("serves"):
            first[box_id] = ("served", reason, True)
        elif sides.get("requests") and not sides.get("consumes"):
            first[box_id] = ("clients", reason, True)
        elif sides.get("consumes"):
            first[box_id] = ("background", reason, True)
        else:
            first[box_id] = ("services", reason, True)
    for box_id, (layer, reason, known) in first.items():
        if layer == "served":
            servers = {
                caller
                for caller in requested_by.get(box_id, ())
                if first.get(caller, (None,))[0] not in ("clients", None)
            }
            layer = "services" if servers else "entry"
        out[box_id] = {"layer": layer, "role": reason, "role_known": known}
    return out


def _area_keys(boxes, layers):
    """Area of each drawn box: its folder, split while too large."""
    keys = {}
    code = [b for b in boxes if layers[b["id"]]["layer"] != "data" or b.get("files")]
    for box in boxes:
        if box not in code:
            keys[box["id"]] = INFRASTRUCTURE_AREA
    if len(boxes) <= ONE_PICTURE:
        for box in boxes:
            keys[box["id"]] = "area:."
        return keys

    def split(members, depth):
        by = {}
        for box in members:
            parts = _folder(box)
            key = "/".join(parts[:depth]) if parts else "."
            by.setdefault(key, []).append(box)
        if len(by) == 1 and depth < MAX_DEPTH:
            only = next(iter(by.values()))
            if any(len(_folder(b)) > depth for b in only):
                split(only, depth + 1)
                return
        for key, group in sorted(by.items()):
            deeper = {"/".join(_folder(b)[: depth + 1]) for b in group}
            if len(group) > AREA_MAX and depth < MAX_DEPTH and len(deeper) > 1:
                split(group, depth + 1)
            else:
                for box in group:
                    keys[box["id"]] = f"area:{key}"

    split(code, 1)
    return keys


def _area_name(key):
    if key == INFRASTRUCTURE_AREA:
        return "Data and infrastructure"
    path = key[len("area:") :]
    return "Whole system" if path == "." else path + "/"


def assemble_architecture(repo_url, snapshot_id, service_map, role_rows, area=None):
    """The drawing at the system level, or of one ``area``."""
    boxes, fold, runs_as = runnable(service_map)
    roles = _roles(role_rows, fold)
    pairs, inside = _runtime_lines(service_map, fold, boxes)
    drawn_ids = sorted(set(fold.values()))
    layers = _layers(drawn_ids, roles, pairs, boxes)
    shown = [boxes[i] for i in drawn_ids if layers[i]["layer"] is not None]
    built_in = [
        {"id": i, "name": boxes[i].get("name"), "kind": boxes[i].get("kind")}
        for i in drawn_ids
        if layers[i]["layer"] is None
    ]
    keys = _area_keys(shown, layers)
    members = {}
    for box in shown:
        members.setdefault(keys[box["id"]], []).append(box["id"])

    def box_out(box_id, outside=False):
        box = boxes[box_id]
        return {
            "id": box_id,
            "name": box.get("name") or box.get("root") or box.get("kind"),
            "kind": box.get("kind"),
            "group": "drawn",
            "root": box.get("root"),
            "manifest": box.get("manifest"),
            "files": box.get("files", 0),
            "shared_name": box.get("shared_name", False),
            "layer": layers[box_id]["layer"],
            "role": layers[box_id]["role"],
            "role_known": layers[box_id]["role_known"],
            "runs_as": runs_as.get(box_id, []),
            "area": keys[box_id],
            "area_name": _area_name(keys[box_id]),
            "outside": outside,
            "open": {"component": box_id} if box.get("files") else None,
        }

    def line_out(src, dst, entry):
        return {
            "id": line_id("DRAWN", src, dst),
            "from": src,
            "to": dst,
            "kind": "DRAWN",
            "reads_as": _label(entry["parts"]),
            "label": _label(entry["parts"]),
            "links": entry["links"],
            "evidence_counts": {},
            "rules": [],
            "contracts": [],
            "members": sorted(entry["members"]),
            "line_kinds": sorted(entry["kinds"]),
            "crosses_areas": keys.get(src) != keys.get(dst),
        }

    shown_ids = {b["id"] for b in shown}
    one_area = len(members) == 1
    if area is None and one_area:
        area = next(iter(members))
    if area is None:
        level_boxes = []
        for key in sorted(members, key=lambda k: (k == INFRASTRUCTURE_AREA, k)):
            ids = members[key]
            counted = Counter(layers[i]["layer"] for i in ids)
            top = min(
                (layer for layer in counted), key=lambda layer: LAYERS.index(layer)
            )
            level_boxes.append(
                {
                    "id": key,
                    "name": _area_name(key),
                    "kind": "area",
                    "group": "area",
                    "root": None if key == INFRASTRUCTURE_AREA else key[len("area:") :],
                    "manifest": None,
                    "files": sum(boxes[i].get("files", 0) for i in ids),
                    "shared_name": False,
                    "layer": top,
                    "layers": {layer: counted[layer] for layer in LAYERS if counted[layer]},
                    "members": sorted(ids),
                    "outside": False,
                    "open": None,
                    "area": key,
                }
            )
        merged = {}
        for (src, dst), entry in pairs.items():
            if src not in shown_ids or dst not in shown_ids:
                continue
            a, b = keys[src], keys[dst]
            if a == b:
                continue
            into = merged.setdefault(
                (a, b), {"parts": {}, "links": 0, "members": [], "kinds": set()}
            )
            for part, names in entry["parts"].items():
                into["parts"].setdefault(part, set()).update(names)
            into["links"] += entry["links"]
            into["members"].extend(entry["members"])
            into["kinds"] |= entry["kinds"]
        level_lines = [line_out(a, b, merged[(a, b)]) for a, b in sorted(merged)]
        for line in level_lines:
            line["crosses_areas"] = True
        level = "system"
    else:
        if area not in members:
            raise ValueError(f"no area {area!r} in this snapshot")
        inner = set(members[area])
        outer = set()
        level_lines = []
        for (src, dst), entry in sorted(pairs.items()):
            if src not in shown_ids or dst not in shown_ids:
                continue
            if src in inner or dst in inner:
                outer |= {src, dst} - inner
                level_lines.append(line_out(src, dst, entry))
        level_boxes = [box_out(i) for i in sorted(inner)] + [
            box_out(i, outside=True) for i in sorted(outer)
        ]
        level = "area"
    return {
        "format": VIEW_FORMAT,
        "level": level,
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "area": None if level == "system" else {"id": area, "name": _area_name(area)},
        "areas": [
            {"id": key, "name": _area_name(key), "boxes": len(ids)}
            for key, ids in sorted(members.items())
        ],
        "layers": [{"id": layer, "name": LAYER_WORDS[layer]} for layer in LAYERS],
        "boxes": level_boxes,
        "lines": level_lines,
        "built_in": built_in,
        "summary": {
            "drawn_boxes": len(shown),
            "areas": len(members),
            "role_from_evidence": sum(1 for b in shown if layers[b["id"]]["role_known"]),
            "by_layer": {
                layer: sum(1 for b in shown if layers[b["id"]]["layer"] == layer)
                for layer in LAYERS
            },
            "built_in": len(built_in),
            "folded_deploy_units": sum(len(v) for v in runs_as.values()),
            "links_inside_boxes": inside,
        },
        "reading": (
            "Boxes are the parts of the system that run, in layers from the "
            "clients down to the data, grouped into areas by the folders they "
            "live in. A deploy unit is drawn as the package it deploys. Each "
            "line says what flows between two boxes, pointing the way it "
            "goes; open a line for the stored links behind it."
        ),
    }


def area_of(service_map, role_rows, component):
    """The drawn box and area a service-map component is drawn in."""
    boxes, fold, _ = runnable(service_map)
    drawn = fold.get(component, component)
    view = assemble_architecture("", "", service_map, role_rows)
    for area in view["areas"]:
        if area["id"] == "area:.":
            return drawn, area["id"]
    # The system level lists each area's members.
    for box in view["boxes"]:
        if drawn in box.get("members", ()):
            return drawn, box["id"]
    return drawn, None


def choose_opening(here, line, links, home, drawn, area):
    """Which view the code at ``line`` opens, and why.

    ``here``: the innermost declaration holding the line (or None).
    ``links``: the stored links leaving that declaration at exactly this
    line, each {"type", "target_kind" (a contract kind or None for code),
    "target", "target_component"}. ``home``: the component of the file.
    One rule for every language: on a declaration, show the declaration;
    elsewhere, open at the lowest level where the line's own links cross a
    boundary.
    """
    lens = {"path": here["file"], "line": line} if here else None
    if here is None:
        if home is None:
            return {"level": "system", "reason": "this file is not part of any component"}
        return {"level": "service", "component": home, "drawn": drawn, "area": area,
                "reason": "no declaration here; showing the component"}
    if line == here.get("line"):
        return {"level": "code", "lens": lens, "component": home, "drawn": drawn,
                "area": area, "reason": f"declaration of {here.get('name')}"}
    contracts = [k for k in links if k.get("target_kind")]
    for cls, level in (("data", "data"), ("message", "data"), ("request", "area")):
        hit = [k for k in contracts if _kind_class(k["target_kind"]) == cls]
        if hit:
            first = sorted(hit, key=lambda k: k["target"])[0]
            verb = first["type"].lower().replace("_", " ")
            return {"level": level, "component": home, "drawn": drawn, "area": area,
                    "contract": first["target"], "lens": lens,
                    "reason": f"this line {verb} {first.get('target_name') or 'a contract'}"}
    away = sorted(
        {k["target_component"] for k in links
         if not k.get("target_kind") and k.get("target_component") not in (None, home)}
    )
    if away:
        return {"level": "area", "component": home, "drawn": drawn, "area": area,
                "toward": away[0], "lens": lens,
                "reason": "this line calls code in another component"}
    if links:
        return {"level": "code", "lens": lens, "component": home, "drawn": drawn,
                "area": area, "reason": "this line's links stay in the component"}
    return {"level": None, "lens": lens, "component": home, "drawn": drawn,
            "area": area, "reason": "no stored links on this line; keep the view"}
