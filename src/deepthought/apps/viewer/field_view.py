"""The path of one field: where a single piece of data lives, how it is copied
from one field to another, where it is stored, and which code writes and
reads each place, grouped by component.

This is the deepest zoom level of the canvas. It starts from one field of a
type, or one column of a table, and follows the links that carry the same
datum to another place:

- ``COPIES_FIELD``: code assigns one field from another (a converter, a
  mapper, a response built from a record), drawn source -> copy;
- ``MAPS_COLUMN``: a type's field is stored in a table column, drawn
  field -> column;
- a field generated from a protobuf message field, and the fields other
  languages generated from that same protobuf field, drawn as the same field.

Each place found is a box. The components whose code writes a place point
at it; the components whose code reads it are pointed at, so the arrows
follow the data across services. Every line opens the stored links behind
it. Nothing here knows a language, framework or ORM: it reads the graph's
own relationship types, as the extractors recorded them.
"""

from .scope_view import home_component
from .system_view import VIEW_FORMAT, line_id, strongest

# A datum's relationship to the place it is carried to.
HOPS = {
    "COPIES": "is copied to",
    "STORED_AS": "is stored as",
    "SAME_FIELD": "is generated as",
}
# Code touching a place: (kind of line, whether data flows into the place).
SITES = {
    "WRITES_FIELD": ("WRITES", True),
    "WRITES_COLUMN": ("WRITES", True),
    "READS_FIELD": ("READS", False),
    "READS_COLUMN": ("READS", False),
}
WORDS = {"WRITES": "writes", "READS": "is read by"}
CODE_WORDS = {"WRITES": "writes", "READS": "reads"}
LINKS_PER_LINE = 200
# How far and how wide the walk from the starting field goes.
MAX_STEPS = 4
MAX_PLACES = 40


def assemble_field_path(
    repo_url, snapshot_id, start, places, hops, sites, homes, keep_links_of=None
):
    """Build the field path view from rows already read.

    ``start``: the id of the field or column the walk started from.
    ``places``: id -> {id, name, kind ("field" or "column"), file, line, step}.
    ``hops``: {from, to, kind (a key of ``HOPS``), evidence_type, rule_id,
    at, file} between places.
    ``sites``: {place, type (a key of ``SITES``), evidence_type, rule_id,
    at, code: {id, name, file, line, kind}}.
    ``homes``: file path -> the components it is part of.
    ``keep_links_of``: a line id whose links are kept in full (evidence).
    """
    if start not in places:
        raise ValueError("no such field or column in this snapshot")
    boxes, lines, kept = {}, {}, []
    left_out = 0

    def home_of(file_path):
        return home_component(homes.get(file_path, [])) if file_path else None

    for place in places.values():
        home = home_of(place.get("file"))
        boxes[place["id"]] = {
            "id": place["id"],
            "name": place["name"],
            "kind": place["kind"],
            "group": "datum",
            "root": None,
            "manifest": None,
            "files": 0,
            "shared_name": False,
            "file_path": place.get("file"),
            "line": place.get("line"),
            "step": place.get("step", 0),
            "start": place["id"] == start,
            "component": (
                home.get("display_name") or home.get("name") or home.get("root")
                if home
                else None
            ),
        }

    def line_for(kind, start_id, end_id, reads_as):
        key = (kind, start_id, end_id)
        line = lines.get(key)
        if line is None:
            line = lines[key] = {
                "id": line_id("FIELD:" + kind, start_id, end_id),
                "from": start_id,
                "to": end_id,
                "kind": kind,
                "reads_as": reads_as,
                "links": 0,
                "evidence_counts": {},
                "rules": [],
                "contracts": [],
                "relationships": {},
            }
        return line

    def count(line, relationship, evidence, rule):
        evidence = evidence or "unknown"
        line["links"] += 1
        line["evidence_counts"][evidence] = line["evidence_counts"].get(evidence, 0) + 1
        line["relationships"][relationship] = (
            line["relationships"].get(relationship, 0) + 1
        )
        if rule and rule not in line["rules"]:
            line["rules"].append(rule)

    def site(place, file_path, line_no, name=None, kind=None):
        return {
            "name": name if name is not None else place.get("name"),
            "file": file_path,
            "line": line_no,
            "kind": kind if kind is not None else place.get("kind"),
        }

    for hop in hops:
        if hop["from"] not in places or hop["to"] not in places:
            continue
        line = line_for(hop["kind"], hop["from"], hop["to"], HOPS[hop["kind"]])
        count(line, hop["kind"], hop.get("evidence_type"), hop.get("rule_id"))
        if keep_links_of is not None and line["id"] == keep_links_of:
            source, target = places[hop["from"]], places[hop["to"]]
            kept.append(
                {
                    "relationship": hop["kind"],
                    "reads_as": HOPS[hop["kind"]],
                    "evidence_type": hop.get("evidence_type") or "unknown",
                    "rule_id": hop.get("rule_id"),
                    "at": hop.get("at"),
                    "source": site(
                        source, hop.get("file") or source.get("file"), hop.get("at")
                    ),
                    "target": site(target, target.get("file"), target.get("line")),
                }
            )

    for row in sites:
        place = places.get(row["place"])
        role = SITES.get(row["type"])
        code = row["code"]
        home = home_of(code.get("file"))
        if place is None or role is None or home is None:
            left_out += 1
            continue
        kind, into = role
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
        start_id, end_id = (
            (component_id, place["id"]) if into else (place["id"], component_id)
        )
        line = line_for(kind, start_id, end_id, WORDS[kind])
        count(line, row["type"], row.get("evidence_type"), row.get("rule_id"))
        if keep_links_of is not None and line["id"] == keep_links_of:
            kept.append(
                {
                    "relationship": row["type"],
                    "reads_as": CODE_WORDS[kind],
                    "evidence_type": row.get("evidence_type") or "unknown",
                    "rule_id": row.get("rule_id"),
                    "at": row.get("at") or code.get("line"),
                    "source": {
                        "name": code.get("name"),
                        "file": code.get("file"),
                        "line": code.get("line"),
                        "kind": code.get("kind"),
                    },
                    "target": site(place, place.get("file"), place.get("line")),
                }
            )

    ordered = []
    for key in sorted(lines):
        line = lines[key]
        line["evidence_type"] = strongest(line["evidence_counts"])
        line["rules"].sort()
        ordered.append(line)
    drawn = sorted(
        boxes.values(),
        key=lambda b: (
            b["group"] != "datum",
            b.get("step", 0),
            b["kind"],
            b["name"],
            b["id"],
        ),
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
    datums = [b for b in drawn if b["group"] == "datum"]
    return {
        "format": VIEW_FORMAT,
        "level": "field",
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "start": start,
        "boxes": drawn,
        "lines": ordered,
        "summary": {
            "boxes": len(drawn),
            "lines": len(ordered),
            "links": sum(line["links"] for line in ordered),
            "places": len(datums),
            "components": len(drawn) - len(datums),
            "unconnected_boxes": 0,
            "links_left_out": left_out,
        },
        "complete": max((b.get("step", 0) for b in datums), default=0) < MAX_STEPS
        and len(datums) < MAX_PLACES,
        "reading": (
            "One piece of data and every place it is carried to: fields it is "
            "copied into, columns it is stored in, fields generated from the "
            "same protobuf field. Components whose code writes a place point "
            "at it; components whose code reads it are pointed at. Links "
            "from code in no component are left out."
        ),
    }
