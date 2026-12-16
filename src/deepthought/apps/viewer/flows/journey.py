"""The journey of one piece of data: the code that writes it, where it is
kept, and each place its value goes from there, one stop per hop, in order.

The stops come from the graph's own walk of what depends on the datum
(``deepthought.query.blast_radius``): the code that reads it, the code that
takes it from that code, the requests it answers and the clients that get
the answer, across components. That walk is a tree; the journey shows its
longest branch, the one crossing the most parts, as the main line, and
folds every other branch beside the stop it leaves from.

Each stop is one place in the code (a file and a line) and the hop that
reached it, so a host can show that line beside it. A contract the value
crosses (a route, a topic, a table) is not a stop: it is named on the stop
that gets the value across it. Nothing here knows a language, framework or
library: stops and words come from the relationship types the extractors
recorded.
"""

from ..maps.system import VIEW_FORMAT

# The words for the hop that brought the value to a stop.
REACHED = {
    "READS": "reads",
    "READS_COLUMN": "reads",
    "READS_FIELD": "reads",
    "READS_VALUE": "reads",
    "READS_ENV": "reads",
    "READS_CONFIG": "reads",
    "READS_METADATA": "reads",
    "CONSUMES": "receives",
    "REQUESTS": "receives",
    "RECEIVES_VALUE": "receives",
    "RECEIVES_RESPONSE": "receives",
    "DELIVERS": "receives",
    "CALLS": "uses",
    "PASSES_VALUE": "uses",
    "FILLS_VALUE": "uses",
    "DISPATCHES_TO": "implements",
    "REFERENCES_FUNCTION": "registers",
    "STORES_VALUE": "keeps",
    "COPIED_FROM": "copies",
    "COPIED_TO": "copies",
}
# The words for a stop that hands the value across a contract.
SENDS = {
    "HANDLES": "answers",
    "RESPONDS_VALUE": "answers",
    "SENDS_VALUE": "sends",
    "PUBLISHES": "publishes",
    "WRITES": "writes",
    "WRITES_COLUMN": "writes",
    "WRITES_FIELD": "writes",
}
# How the code that puts the value in the datum is linked to it.
WRITES = ("WRITES", "WRITES_COLUMN", "WRITES_FIELD", "WRITES_VALUE", "PUBLISHES")
# Kinds of datum that keep a value (else the datum is a contract the value
# crosses, such as a route).
DATA = (
    "Field",
    "DbColumn",
    "DbTable",
    "Datastore",
    "MessageDestination",
    "EnvironmentVariable",
    "ConfigKey",
    "Value",
)
MAX_STOPS = 24
MAX_BRANCHES = 8


def assemble_journey(
    repo_url,
    snapshot_id,
    subject,
    writers,
    nodes,
    parent,
    part_of,
    complete=True,
    host=None,
    fills=(),
):
    """Build the journey view from what was read.

    ``subject``: {id, name, kind, file, line}, the datum and where it is
    declared. ``writers``: {code: {id, name, kind, file, line}, type, at,
    evidence_type} for each link that puts a value into the datum.
    ``nodes``/``parent``: the walk from the datum (``blast_radius`` trace):
    each node's {qualified_name, name, kind, file, start_line, contract,
    contract_kind}, and the first hop back to the datum, (node, edge type,
    line, evidence, ...). ``part_of``: file path -> the drawn part
    {id, name, kind} it is in, or None. ``host``: the drawn part that runs
    the database holding the datum (HOSTS_TABLE), its stop's part. ``fills``:
    {name, file, line, scan_file, scan_line} of each field a row read copies
    the datum (or, for a table, one of its columns) into (MAPS_COLUMN with the Scan's place): each is named on
    the stop of that file nearest above the Scan.
    """
    children = {}
    for key, hop in parent.items():
        if key in nodes and hop[0] in nodes:
            children.setdefault(hop[0], []).append(key)
    roots = [key for key in nodes if key not in parent]

    def order(key):
        node = nodes[key]
        return (node.get("file") or "", _line(key, node, parent) or 0, key)

    for keys in children.values():
        keys.sort(key=order)

    # The best path down from each node: the most parts crossed, then the
    # most contracts crossed, then the longest.
    best = {}

    def score(key, seen=()):
        if key in best:
            return best[key]
        node = nodes[key]
        here = (
            {_part_id(part_of(node.get("file")))} - {None}
            if not node.get("contract")
            else set()
        )
        crossed = 1 if node.get("contract") else 0
        options = [
            score(child, seen + (key,))
            for child in children.get(key, [])
            if child not in seen
        ]
        top = max(options, key=lambda o: o[0], default=None)
        if top is None:
            result = ((len(here), crossed, 1), here, [key])
        else:
            parts = here | top[1]
            result = (
                (len(parts), crossed + top[0][1], top[0][2] + 1),
                parts,
                [key] + top[2],
            )
        best[key] = result
        return result

    main_keys = []
    for root in sorted(roots, key=order):
        path = score(root)[2]
        if len(path) > len(main_keys):
            main_keys = path

    stops = []
    datum = {
        "verb": "holds" if subject.get("kind") in DATA else "carries",
        "part": host or part_of(subject.get("file")),
        "code": {
            "id": subject["id"],
            "name": subject.get("name"),
            "kind": subject.get("kind"),
        },
        "file": subject.get("file"),
        "line": subject.get("line"),
        "how": None,
        "evidence_type": None,
        "across": None,
    }
    ordered_writers = sorted(
        writers,
        key=lambda w: (w["code"].get("file") or "", w.get("at") or 0, w["code"]["id"]),
    )
    for writer in ordered_writers[:1]:
        stops.append(_writer_stop(writer, part_of))
    stops.append(datum)
    shown = set()
    for key in main_keys:
        shown.add(key)
        if nodes[key].get("contract") or key in roots:
            continue
        stops.append(_stop(key, nodes, parent, children, part_of))
    stops = stops[:MAX_STOPS]
    for number, stop in enumerate(stops, 1):
        stop["number"] = number
    for fill in fills:
        above = [
            stop
            for stop in stops
            if stop is not datum
            and stop["file"] == fill.get("scan_file")
            and (stop["line"] or 0) <= (fill.get("scan_line") or 0)
        ]
        if above:
            into = max(above, key=lambda stop: stop["line"] or 0).setdefault(
                "fills", []
            )
            field = {k: fill.get(k) for k in ("name", "file", "line")}
            if field not in into:
                into.append(field)
    at_of = {}
    for stop in stops:
        if stop["code"]:
            at_of.setdefault(stop["code"]["id"], stop["number"])
    datum_number = next(s["number"] for s in stops if s is datum)

    branches = []
    for writer in ordered_writers[1:]:
        branches.append(
            {
                "at": datum_number,
                "before": True,
                "stops": [_writer_stop(writer, part_of)],
            }
        )
    left_out = 0
    for key in main_keys:
        for child in children.get(key, []):
            if child in shown:
                continue
            path = [k for k in score(child)[2] if k not in shown]
            shown.update(path)
            steps = [
                _stop(k, nodes, parent, children, part_of)
                for k in path
                if not nodes[k].get("contract")
            ]
            if not steps:
                continue
            node = nodes[key]
            at = (
                at_of.get(node.get("qualified_name"))
                if not node.get("contract")
                else None
            ) or (datum_number if key in roots else None)
            if at is None:
                # Off a contract: from the stop that got the value across it.
                at = next(
                    (
                        s["number"]
                        for s in stops
                        if (s["across"] or {}).get("id") == node.get("qualified_name")
                    ),
                    datum_number,
                )
            branches.append({"at": at, "before": False, "stops": steps})
    left_out += sum(
        1
        for key in nodes
        if key not in shown and key not in roots and not nodes[key].get("contract")
    )
    for branch in branches[MAX_BRANCHES:]:
        left_out += len(branch["stops"])
    branches = branches[:MAX_BRANCHES]
    for branch in branches:
        for number, stop in enumerate(branch["stops"], 1):
            stop["number"] = number
    parts = []
    for stop in stops:
        part = stop.get("part")
        if part and part["id"] not in [p["id"] for p in parts]:
            parts.append(part)
    return {
        "format": VIEW_FORMAT,
        "level": "journey",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "subject": {
            key: subject.get(key) for key in ("id", "name", "kind", "file", "line")
        },
        "stops": stops,
        "branches": branches,
        "parts": parts,
        "left_out": left_out,
        "complete": bool(complete),
        "status": "succeeded",
    }


def _part_id(part):
    return part["id"] if part else None


def _line(key, node, parent):
    hop = parent.get(key)
    line = hop[2] if hop and len(hop) > 2 else None
    return line if isinstance(line, int) else node.get("start_line")


def _writer_stop(writer, part_of):
    code = writer["code"]
    return {
        "verb": "writes",
        "part": part_of(code.get("file")),
        "code": {"id": code["id"], "name": code.get("name"), "kind": code.get("kind")},
        "file": code.get("file"),
        "line": writer.get("at") or code.get("line"),
        "how": writer.get("type"),
        "evidence_type": writer.get("evidence_type"),
        "across": None,
    }


def _stop(key, nodes, parent, children, part_of):
    node = nodes[key]
    hop = parent.get(key) or (None, None)
    how = hop[1]
    verb = REACHED.get(how, (how or "").lower().replace("_", " ") or "uses")
    # Handing the value on across a contract names the stop by that.
    for child in children.get(key, []):
        if nodes[child].get("contract"):
            sent = SENDS.get((parent.get(child) or (None, None))[1])
            if sent:
                verb = sent
                break
    across = None
    before = nodes.get(hop[0]) if hop[0] is not None else None
    if before is not None and before.get("contract") and hop[0] in parent:
        across = {
            "id": before.get("qualified_name"),
            "name": before.get("name"),
            "kind": before.get("contract_kind"),
        }
    return {
        "verb": verb,
        "part": part_of(node.get("file")),
        "code": {
            "id": node.get("qualified_name"),
            "name": node.get("name"),
            "kind": node.get("kind"),
        },
        "file": node.get("file"),
        "line": _line(key, node, parent),
        "how": how,
        "evidence_type": hop[3] if len(hop) > 3 else None,
        "across": across,
    }
