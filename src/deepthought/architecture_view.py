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

import re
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
ROLE_TYPES = tuple(sorted(set(SERVES + REQUESTS + CONSUMES + PUBLISHES + DATA_ROLES)))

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
# The most areas one level shows besides data and infrastructure.
AREA_COUNT = 8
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


def short_name(box):
    """A box's name as a drawing shows it: the last part of a path-like
    declared name (a Go module path, ``Deployment/namespace/name``), and
    a scoped package name as written."""
    name = box.get("name") or box.get("root") or box.get("kind") or ""
    if name.startswith("@") or "/" not in name.strip("/"):
        return name
    parts = name.strip("/").split("/")
    # A Go module's major version suffix (``.../example/v2``) names a version,
    # not the module: keep the part before it.
    if len(parts) > 1 and re.fullmatch(r"v[0-9]+", parts[-1]):
        return "/".join(parts[-2:])
    return parts[-1]


def _build_folder(box):
    """Where a deploy unit's build lives: its build context, or the folder
    of its Dockerfile when the context is the whole repository."""
    root = box.get("root")
    if root == "" and box.get("dockerfile"):
        return box["dockerfile"].rsplit("/", 1)[0] if "/" in box["dockerfile"] else ""
    return root


def _folder(box):
    root = (
        _build_folder(box) if box.get("kind") in DEPLOYMENT_KINDS else box.get("root")
    )
    if root not in (None, ""):
        return [p for p in root.split("/") if p]
    if root == "":
        return []
    manifest = box.get("manifest") or ""
    return [p for p in manifest.split("/") if p][:-1]


def _unit_identity(box):
    """What a deploy unit is called where it runs: its kind and the last
    part of its declared name.

    The same workload is often declared in several manifests: a base and
    its overlays, one Compose file per environment, a chart and a rendered
    release, one copy per namespace. Each declaration is a separate
    component in the graph, but they all run as one thing, which the
    orchestrator names by kind and name. Kubernetes names read
    ``Kind/name`` or ``Kind/namespace/name``; the resource kind and the
    name are kept, the namespace dropped."""
    name = box.get("name") or ""
    parts = name.split("/")
    if len(parts) > 1:
        return (box.get("kind"), parts[0], parts[-1])
    return (box.get("kind"), None, name)


def runnable(service_map, role_rows=()):
    """Fold deploy units into what they deploy.

    A unit that deploys several packages (an image that ships a server
    beside the files it serves and the tools it bundles) runs the one of
    them that serves requests, when exactly one does.

    Returns (boxes by id, fold: drawn id of every service-map box,
    runs_as: drawn id -> the deploy units drawn as it)."""
    boxes = {b["id"]: dict(b) for b in service_map["boxes"]}
    serving = {r["component"] for r in role_rows if r["relation"] in SERVES}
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
        if len(deployed & serving) == 1:
            return next(iter(deployed & serving))
        selected = selects.get(unit, set())
        if not deployed and len(selected) == 1:
            return target(next(iter(selected)), seen + (unit,))
        return unit

    for box_id in sorted(boxes):
        fold[box_id] = target(box_id)
    # Declarations of one unit in several manifests run as one thing: when
    # the declarations that link to code agree on the package, all of them
    # are drawn as it; when none links to code, they are drawn as one box.
    same = {}
    for box_id in sorted(boxes):
        if boxes[box_id].get("kind") in DEPLOYMENT_KINDS:
            same.setdefault(_unit_identity(boxes[box_id]), []).append(box_id)
    for ids in same.values():
        if len(ids) < 2:
            continue
        targets = agreed = {fold[i] for i in ids if fold[i] != i}
        if len(targets) > 1:
            # One declaration runs a workspace, another a package inside
            # it (a dev setup mounting the whole repository beside an image
            # built for one package): the package inside says more.
            deepest = max(targets, key=lambda t: (len(_folder(boxes[t])), t))
            inner = _folder(boxes[deepest])
            if any(
                _folder(boxes[t]) != inner[: len(_folder(boxes[t]))] for t in targets
            ):
                continue
            targets = {deepest}
        # With no package, the declaration naming a build context speaks
        # for the rest.
        into = (
            next(iter(targets))
            if targets
            else min(ids, key=lambda i: (boxes[i].get("root") is None, i))
        )
        for i in ids:
            if fold[i] == i or fold[i] in agreed:
                fold[i] = into
    # A unit selecting a unit that was just folded follows it.
    for box_id in sorted(boxes):
        for _ in range(len(boxes)):
            if fold[fold[box_id]] == fold[box_id]:
                break
            fold[box_id] = fold[fold[box_id]]
    runs_as = {}
    for box_id, drawn in fold.items():
        if drawn != box_id:
            unit = boxes[box_id]
            runs_as.setdefault(drawn, []).append(
                {
                    "id": box_id,
                    "name": unit.get("name"),
                    "kind": unit.get("kind"),
                    "manifest": unit.get("manifest"),
                }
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
            for contract in line["contracts"] or [
                {"kind": "contract", "name": None, "id": line["id"]}
            ]:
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
            # The words a configured connection carries come from its own
            # address (scheme and port); with none, the line reads as the
            # setting that holds the address (see _words).
            entry["parts"].setdefault((verb, None), set()).update(
                line.get("wire") or ()
            )
            entry.setdefault("settings", set()).update(line.get("settings") or ())
            entry["links"] += line["links"]
            entry["members"].append(line["id"])
            entry["kinds"].add(kind)
    return pairs, inside


# How a method contract is called, in words.
PROTOCOL_WORDS = {"GrpcMethod": "gRPC", "JsonRpcMethod": "JSON-RPC"}


def _contract_short(kind, name):
    """A method contract by its method: ``pkg.Service/Method`` reads
    ``Service/Method``; other contracts keep their written name."""
    if kind in ("GrpcMethod", "JsonRpcMethod") and name and "/" in name:
        service, method = name.rsplit("/", 1)
        return f"{service.rsplit('.', 1)[-1]}/{method}"
    return name


def _label(parts):
    """``calls · 3 HTTP routes``, or the one contract's name.

    A configured connection reads as what its address says (``HTTP :8080``)
    and as nothing when its address says nothing. Between boxes that
    already call, send or share through a contract it says the same thing
    again, so it is left out of the words (the line's members still hold
    it)."""
    words = []
    if any(kind is not None for _, kind in parts):
        parts = {p: n for p, n in parts.items() if p[1] is not None}
    for (verb, kind), names in sorted(
        parts.items(), key=lambda p: (p[0][0], p[0][1] or "")
    ):
        if kind is None:
            if names:
                shown = sorted(names)
                words.append(
                    shown[0] + (f" +{len(shown) - 1}" if len(shown) > 1 else "")
                )
        elif len(names) == 1 and verb == "calls" and kind in PROTOCOL_WORDS:
            # One method called: the method and how it is called
            # (``PlaceOrder · gRPC``); a route is its written name.
            name = next(iter(names))
            method = name.rsplit("/", 1)[-1] if "/" in name else name
            words.append(f"{method} · {PROTOCOL_WORDS[kind]}")
        elif len(names) == 1 and verb == "calls" and kind == "HttpRoute":
            words.append(next(iter(names)))
        elif len(names) == 1:
            words.append(f"{verb} · {_contract_short(kind, next(iter(names)))}")
        else:
            words.append(f"{verb} · {_noun(kind, len(names))}")
    return "; ".join(words)


def _words(entry):
    """A drawn line's words: its label, or, for a configured connection whose
    address names no scheme or port, the setting that holds the address
    (``FRONTEND_ADDR``), so the reader knows where to look."""
    words = _label(entry["parts"])
    if words or any(kind is not None for _, kind in entry["parts"]):
        return words
    settings = sorted(entry.get("settings") or ())
    if not settings:
        return ""
    return settings[0] + (f" +{len(settings) - 1}" if len(settings) > 1 else "")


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
            if box.get("kind") in DEPLOYMENT_KINDS:
                # No code of this repository is linked to the unit: it runs
                # an image built elsewhere, or one whose build was not
                # traced. Drawn only when something here talks to it.
                if box.get("root") is not None:
                    # It builds from a folder of this repository, but the
                    # build was not traced to one package.
                    built = _build_folder(box)
                    where = built + "/" if built else "the repository root"
                    first[box_id] = (
                        "services",
                        f"builds from {where}; the package it runs is not linked",
                        False,
                    )
                elif box_id in linked:
                    first[box_id] = (
                        "data",
                        "runs an image no code here is linked to",
                        True,
                    )
                else:
                    first[box_id] = (
                        None,
                        "deployed; no code or runtime link found",
                        True,
                    )
            elif box_id in linked:
                first[box_id] = (
                    "services",
                    "linked at run time, no contract role found",
                    False,
                )
            else:
                first[box_id] = (
                    None,
                    "builds into other packages; no runtime link",
                    True,
                )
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


def _area_keys(boxes, layers, pairs=None):
    """Area of each drawn box, and each area's name.

    Areas are the folders the boxes live in, split while too large. When
    the folders give more than ``AREA_COUNT`` areas (many sibling folders
    of one or two boxes each), sibling folders are put together by the
    runtime lines between them: folders not linked to the rest form one
    area, and the most strongly linked folders are merged (greatest gain in
    modularity first) until ``AREA_COUNT`` remain. Such areas are marked
    suggested: they come from the links, not from declared structure."""
    keys = {}
    names = {INFRASTRUCTURE_AREA: "Data and infrastructure", "area:.": "Whole system"}
    code = [b for b in boxes if layers[b["id"]]["layer"] != "data" or b.get("files")]
    for box in boxes:
        if box not in code:
            keys[box["id"]] = INFRASTRUCTURE_AREA
    if len(boxes) <= ONE_PICTURE:
        for box in boxes:
            keys[box["id"]] = "area:."
        return keys, names, set()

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
                    names[f"area:{key}"] = "Whole system" if key == "." else key + "/"

    split(code, 1)
    code_ids = {b["id"] for b in code}
    seeds = sorted({keys[i] for i in code_ids})
    suggested = set()
    if len(seeds) <= AREA_COUNT:
        return keys, names, suggested
    # Merge sibling folders by the lines between them.
    size = Counter(keys[i] for i in code_ids)
    weight = Counter()
    for src, dst in pairs or {}:
        if src in code_ids and dst in code_ids and keys[src] != keys[dst]:
            weight[tuple(sorted((keys[src], keys[dst])))] += 1
    group = {seed: seed for seed in seeds}
    members = {seed: [seed] for seed in seeds}
    degree = Counter()
    for (x, y), w in weight.items():
        degree[x] += w
        degree[y] += w
    lonely = [seed for seed in seeds if not degree[seed]]
    if len(lonely) > 1:
        lead = "area:~unlinked"
        members[lead] = lonely
        for seed in lonely:
            del members[seed]
            group[seed] = lead
    total = 2 * sum(weight.values()) or 1

    def between(x, y):
        return sum(w for (p, q), w in weight.items() if {group[p], group[q]} == {x, y})

    def deg(x):
        return sum(degree[seed] for seed in members[x])

    def weight_of(x):
        return sum(size[seed] for seed in members[x])

    while len(members) > AREA_COUNT:
        live = sorted(k for k in members if k != "area:~unlinked")
        best = None
        for i, x in enumerate(live):
            for y in live[i + 1 :]:
                e = between(x, y)
                if not e:
                    continue
                gain = 2 * (e / total - (deg(x) / total) * (deg(y) / total))
                rank = (-gain, weight_of(x) + weight_of(y), x, y)
                if best is None or rank < best[0]:
                    best = (rank, x, y)
        if best is None:
            # No lines left between areas: put the two smallest together.
            x, y = sorted(live, key=lambda k: (weight_of(k), k))[:2]
        else:
            _, x, y = best
        for seed in members[y]:
            group[seed] = x
        members[x] += members.pop(y)
    seed_of = dict(keys)
    box_lines = Counter()
    for src, dst in pairs or {}:
        box_lines[src] += 1
        box_lines[dst] += 1
    for lead, seeds_in in members.items():
        if len(seeds_in) == 1 and lead != "area:~unlinked":
            continue
        ordered = sorted(seeds_in, key=lambda k: (-size[k], -degree[k], k))
        key = "area:~unlinked" if lead == "area:~unlinked" else ordered[0] + "+"
        if lead == "area:~unlinked":
            names[key] = "Not linked to the rest"
        else:
            # Named after its busiest part, the one most of its lines run
            # through, as people name an area after what sits at its centre
            # ("the checkout area"); the parts are listed under the name.
            # A package at the root of the repository holds the whole
            # repository, so it names the area only when nothing else can.
            inside = sorted(
                (b for b in code if group[seed_of[b["id"]]] == lead),
                key=lambda b: (
                    (b.get("root") or "") in ("", "."),
                    -box_lines[b["id"]],
                    -(b.get("files") or 0),
                    b["id"],
                ),
            )
            names[key] = short_name(inside[0])
        suggested.add(key)
        for box_id in code_ids:
            if group[seed_of[box_id]] == lead:
                keys[box_id] = key
    return keys, names, suggested


def assemble_architecture(repo_url, snapshot_id, service_map, role_rows, area=None):
    """The drawing at the system level, or of one ``area``."""
    boxes, fold, runs_as = runnable(service_map, role_rows)
    roles = _roles(role_rows, fold)
    pairs, inside = _runtime_lines(service_map, fold, boxes)
    drawn_ids = sorted(set(fold.values()))
    layers = _layers(drawn_ids, roles, pairs, boxes)
    shown = [boxes[i] for i in drawn_ids if layers[i]["layer"] is not None]
    built_in = [
        {"id": i, "name": boxes[i].get("name"), "kind": boxes[i].get("kind")}
        for i in drawn_ids
        if layers[i]["layer"] is None and boxes[i].get("kind") not in DEPLOYMENT_KINDS
    ]
    not_linked = [
        {
            "id": i,
            "name": boxes[i].get("name"),
            "kind": boxes[i].get("kind"),
            "manifest": boxes[i].get("manifest"),
            "declarations": 1 + len(runs_as.get(i, [])),
        }
        for i in drawn_ids
        if layers[i]["layer"] is None and boxes[i].get("kind") in DEPLOYMENT_KINDS
    ]
    keys, area_names, suggested = _area_keys(shown, layers, pairs)
    # An area of one box is named by that box.
    alone = Counter(keys[b["id"]] for b in shown)
    for b in shown:
        key = keys[b["id"]]
        if alone[key] == 1 and key not in (INFRASTRUCTURE_AREA, "area:."):
            area_names[key] = short_name(b)

    def _area_name(key):
        return area_names.get(key, key[len("area:") :] + "/")

    members = {}
    for box in shown:
        members.setdefault(keys[box["id"]], []).append(box["id"])

    def box_out(box_id, outside=False):
        box = boxes[box_id]
        return {
            "id": box_id,
            "name": short_name(box),
            "full_name": box.get("name"),
            "kind": box.get("kind"),
            "group": "drawn",
            "root": box.get("root"),
            "manifest": box.get("manifest"),
            "files": box.get("files", 0),
            "shared_name": box.get("shared_name", False),
            "layer": layers[box_id]["layer"],
            "role": layers[box_id]["role"],
            "role_known": layers[box_id]["role_known"],
            "runs_as": [
                {**unit, "name": short_name(unit)} for unit in runs_as.get(box_id, [])
            ],
            "area": keys[box_id],
            "area_name": _area_name(keys[box_id]),
            "outside": outside,
            "open": {"component": box_id} if box.get("files") else None,
        }

    def line_out(src, dst, entry):
        words = _words(entry)
        return {
            "id": line_id("DRAWN", src, dst),
            "from": src,
            "to": dst,
            "kind": "DRAWN",
            "reads_as": words,
            "label": words,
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
        box_lines = Counter()
        for src, dst in pairs:
            box_lines[src] += 1
            box_lines[dst] += 1
        level_boxes = []
        for key in sorted(members, key=lambda k: (k == INFRASTRUCTURE_AREA, k)):
            ids = members[key]
            counted = Counter(layers[i]["layer"] for i in ids)
            # An area sits in the layer of its busiest box (the one with
            # the most lines), the box merged areas are named by: a server
            # area holding one small client stays with the entry points.
            busiest = min(
                ids,
                key=lambda i: (
                    -box_lines[i],
                    -(boxes[i].get("files") or 0),
                    LAYERS.index(layers[i]["layer"]),
                    i,
                ),
            )
            top = layers[busiest]["layer"]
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
                    "layers": {
                        layer: counted[layer] for layer in LAYERS if counted[layer]
                    },
                    "members": sorted(ids),
                    # The parts by name, busiest first, for the line under the area's name.
                    "part_names": [
                        short_name(boxes[i])
                        for i in sorted(ids, key=lambda i: (-box_lines[i], i))
                    ],
                    "suggested": key in suggested,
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
            into.setdefault("settings", set()).update(entry.get("settings") or ())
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
            {
                "id": key,
                "name": _area_name(key),
                "boxes": len(ids),
                "suggested": key in suggested,
            }
            for key, ids in sorted(members.items())
        ],
        "layers": [{"id": layer, "name": LAYER_WORDS[layer]} for layer in LAYERS],
        "boxes": level_boxes,
        "lines": level_lines,
        "built_in": built_in,
        "not_linked": not_linked,
        "summary": {
            "drawn_boxes": len(shown),
            "areas": len(members),
            "role_from_evidence": sum(
                1 for b in shown if layers[b["id"]]["role_known"]
            ),
            "by_layer": {
                layer: sum(1 for b in shown if layers[b["id"]]["layer"] == layer)
                for layer in LAYERS
            },
            "built_in": len(built_in),
            "not_linked": len(not_linked),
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
    _, fold, _ = runnable(service_map, role_rows)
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


def contract_ends(service_map, role_rows, component):
    """Each contract's drawn boxes, with their link to it, other than the
    box ``component`` is drawn in: who is at the other end of a request,
    message or route the component shares."""
    boxes, fold, _ = runnable(service_map, role_rows)
    own = fold.get(component, component)
    ends = {}
    for row in role_rows:
        if row["component"] is None:
            continue
        drawn = fold.get(row["component"], row["component"])
        if drawn == own or drawn not in boxes:
            continue
        found = ends.setdefault(row["contract"], [])
        end = {
            "relation": row["relation"],
            "id": drawn,
            "name": short_name(boxes[drawn]),
            "kind": boxes[drawn].get("kind"),
        }
        if end not in found:
            found.append(end)
    for found in ends.values():
        found.sort(key=lambda e: (e["relation"], e["name"], e["id"]))
    return ends


def library_ids(service_map, role_rows):
    """Ids of the packages that only build into others (not drawn)."""
    view = assemble_architecture("", "", service_map, role_rows)
    return {b["id"] for b in view["built_in"]}


def toward_box(service_map, role_rows, contract, component, drawn):
    """The drawn box at the other end of a line's hop: the box serving a
    requested ``contract`` (or providing the one it uses), else the drawn
    box of ``component``; None when it is the line's own box."""
    _, fold, _ = runnable(service_map, role_rows)
    if contract:
        servers = sorted(
            {
                fold.get(r["component"], r["component"])
                for r in role_rows
                if r["contract"] == contract
                and r["relation"] in SERVES + CONSUMES
                and r["component"] is not None
            }
            - {drawn}
        )
        if servers:
            return servers[0]
    if component:
        other = fold.get(component, component)
        return None if other == drawn else other
    return None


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
            return {
                "level": "system",
                "reason": "this file is not part of any running part of the system",
            }
        return {
            "level": "service",
            "component": home,
            "drawn": drawn,
            "area": area,
            "reason": "the cursor is not on a function or type, so this shows the part of the system the file is in",
        }
    if line == here.get("line"):
        return {
            "level": "code",
            "lens": lens,
            "component": home,
            "drawn": drawn,
            "area": area,
            "reason": f"the cursor is on {here.get('name')}",
        }
    contracts = [k for k in links if k.get("target_kind")]
    for cls, level in (("data", "data"), ("message", "data"), ("request", "area")):
        hit = [k for k in contracts if _kind_class(k["target_kind"]) == cls]
        if hit:
            first = min(hit, key=lambda k: k["target"])
            verb = first["type"].lower().replace("_", " ")
            return {
                "level": level,
                "component": home,
                "drawn": drawn,
                "area": area,
                "contract": first["target"],
                "lens": lens,
                "reason": f"this line {verb} {first.get('target_name') or 'a contract'}",
            }
    away = sorted(
        {
            k["target_component"]
            for k in links
            if not k.get("target_kind")
            and k.get("target_component") not in (None, home)
        }
    )
    if away:
        return {
            "level": "area",
            "component": home,
            "drawn": drawn,
            "area": area,
            "toward": away[0],
            "lens": lens,
            "reason": "this line calls code in another part of the system",
        }
    if links:
        return {
            "level": "code",
            "lens": lens,
            "component": home,
            "drawn": drawn,
            "area": area,
            "reason": "this line only uses code in its own part of the system",
        }
    return {
        "level": None,
        "lens": lens,
        "component": home,
        "drawn": drawn,
        "area": area,
        "reason": "this line calls, serves and stores nothing elsewhere, so the view stays as it was",
    }
