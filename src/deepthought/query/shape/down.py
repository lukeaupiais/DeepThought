"""A change stated above functions, rolled down to the flows and functions
it implies.

A developer states a change where they think about it: an area, a part, a
contract, a table or column, or one flow ("this route answers less", "this
table is written differently"). The plan's statements (``planning.
statements``) are made on functions. ``roll_down`` finds, from links only,
the functions such a change lands on and the statement each one takes, and
the flows that run them, so the change can be read and planned at every
level:

- an **area** holds the parts it groups (``Area -GROUPS-> Component``);
- a **part** holds the flows that start in its files (``PART_OF``);
- a **contract** is served by the flows that handle or consume it, and
  reached by the flows that request or publish it;
- a **table or column** is written by the declarations that write it (a
  table also through its columns, ``HAS_COLUMN``) and read by flows that
  read it;
- a **flow** is itself.

Which functions take the statement depends on its kind, the same for every
subject:

- ``range``, ``input``, ``failure``, ``order``: the code that starts each
  flow the subject holds (a handler, a consumer, code nothing calls), where
  the flow takes its input, answers and decides; on data, ``failure`` and
  ``order`` land on its writers, named by ``data``;
- ``effects``: the declarations in those flows that write or send (on data:
  its writers, with ``data`` naming it);
- ``shape``: the types a contract carries, whose header the step must give
  (``signature``); a part, area or flow has the contracts its flows serve.

The statements then reach further on their own (the clients of a contract,
the readers of the data) when the plan holds them. Nothing here reads a
name: every hop is a link type.
"""

from __future__ import annotations

from collections import defaultdict

from .flows import flow_cards
from .levels import start_file

KINDS = ("shape", "range", "failure", "effects", "order", "input")
# Statement kinds that take ``data``: the data whose writing changes.
DATA_KINDS = ("failure", "effects", "order")
LEVELS = ("area", "part", "contract", "data", "flow")

# A subject by its qualified name, its name, or the last part of its
# qualified name (a topic named in code, without the broker before it).
# Tables and columns are contracts too: the most specific label names the
# level.
_SUBJECT = (
    "MATCH (n) WHERE (n:Area OR n:Component OR n:Contract) "
    "AND (n.qualified_name = $subject OR n.name = $subject "
    "OR n.qualified_name ENDS WITH '::' + $subject) "
    "RETURN elementId(n) AS id, n.qualified_name AS key, "
    "coalesce(n.display_name, n.name, n.qualified_name) AS name, "
    "CASE WHEN n:DbTable THEN 'DbTable' WHEN n:DbColumn THEN 'DbColumn' "
    "WHEN n:Contract THEN 'Contract' WHEN n:Component THEN 'Component' "
    "ELSE 'Area' END AS label "
    "ORDER BY n.qualified_name = $subject DESC, n.name = $subject DESC, key"
)

_AREA_PARTS = (
    "MATCH (a)-[:GROUPS]->(c:Component) WHERE elementId(a) = $id "
    "RETURN elementId(c) AS id"
)

_PART_FILES = (
    "MATCH (f:File)-[:PART_OF]->(c) WHERE elementId(c) IN $ids "
    "RETURN DISTINCT f.path AS file"
)

_CARRIED = (
    "MATCH (c:Contract)-[r:CARRIES]->(t) WHERE elementId(c) IN $ids "
    "RETURN DISTINCT elementId(t) AS id, r.direction AS direction, "
    "c.name AS contract"
)

_WRITERS = (
    (
        "MATCH (d)-[:WRITES|WRITES_COLUMN]->(t) WHERE elementId(t) = $id "
        "RETURN DISTINCT elementId(d) AS id"
    ),
    (
        "MATCH (x)-[:HAS_COLUMN]->(t)<-[:WRITES|WRITES_COLUMN]-(d) "
        "WHERE elementId(x) = $id RETURN DISTINCT elementId(d) AS id"
    ),
)

_READERS = (
    (
        "MATCH (d)-[:READS|READS_COLUMN]->(t) WHERE elementId(t) = $id "
        "RETURN DISTINCT elementId(d) AS id"
    ),
    (
        "MATCH (x)-[:HAS_COLUMN]->(t)<-[:READS|READS_COLUMN]-(d) "
        "WHERE elementId(x) = $id RETURN DISTINCT elementId(d) AS id"
    ),
)

_EFFECT_HOLDERS = (
    "MATCH (d)-[:WRITES|WRITES_COLUMN|SETS_METADATA|REQUESTS|PUBLISHES]->() "
    "WHERE elementId(d) IN $ids RETURN DISTINCT elementId(d) AS id"
)

_DECLARATIONS = (
    "MATCH (d) WHERE elementId(d) IN $ids "
    "RETURN elementId(d) AS id, d.qualified_name AS key, d.name AS name, "
    "coalesce(d.file_path, d.path) AS file, d.start_line AS line"
)

_CONTRACT_IDS = (
    "MATCH (c:Contract) WHERE c.name IN $names "
    "RETURN elementId(c) AS id, c.name AS name"
)


def _rank(row, subject):
    return (row["key"] == subject, row["name"] == subject)


class Unsupported(ValueError):
    """A statement kind that does not apply to the subject's level."""


def level_of(label):
    return {
        "Area": "area",
        "Component": "part",
        "Contract": "contract",
        "DbTable": "data",
        "DbColumn": "data",
    }.get(label)


def held_flows(cards, level, *, files=(), contract=None, readers=(), writers=()):
    """``[(card, role)]``: the flows a subject at ``level`` holds, and why
    (pure; see the module)."""
    out = []
    for card in cards:
        nodes = set(card.get("nodes") or ())
        if level in ("area", "part"):
            if start_file(card) in files:
                out.append((card, "starts here"))
        elif level == "contract":
            if card["start"].get("contract") == contract:
                out.append((card, "serves it"))
            elif any(e["what"] == contract for e in card.get("sends") or ()):
                out.append((card, "sends to it"))
        elif level == "data":
            if nodes & set(writers):
                out.append((card, "writes it"))
            elif nodes & set(readers):
                out.append((card, "reads it"))
    return out


def statement(kind, data=None, part=None):
    one = {"kind": kind}
    if data and kind in DATA_KINDS:
        one["data"] = data
    if part and kind in ("range", "input"):
        one["part"] = part
    return one


async def _ids(read, query, **params):
    return [row["id"] for row in await read(query, **params)]


async def _code_of(read, queries, ident):
    """The declarations the data ``ident`` names is linked to by ``queries``
    (the data itself, and a table's columns)."""
    found = set()
    for query in queries:
        found |= set(await _ids(read, query, id=ident))
    return sorted(found)


async def _declarations(read, ids):
    out = {}
    ids = sorted(ids)
    for at in range(0, len(ids), 500):
        for row in await read(_DECLARATIONS, ids=ids[at : at + 500]):
            out[row["id"]] = row
    return out


async def roll_down(read, subject, kind, *, part=None, cards=None, **options):
    """What a ``kind`` statement on ``subject`` implies (see the module).

    ``subject``: an area, part, contract, table or column, by qualified
    name or name, or a flow by its id (its contract, or ``file:name``);
    ``part``: the parameter or request field a ``range`` or ``input``
    statement is about. Returns ``{subject, kind, flows, functions, steps,
    needs}``: ``steps`` are editPlan steps (behaviour, with the statement
    in ``exactly``) on each function; ``needs`` names what the steps still
    need from the person (a header for ``shape``)."""
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise Unsupported(f"kind is one of {', '.join(KINDS)} (got {kind or 'none'})")
    if cards is None:
        cards = (await flow_cards(read, keep_nodes=True, **options))["flows"]
    found = await read(_SUBJECT, subject=subject)
    if (
        len(found) > 1
        and found[1]["key"] != found[0]["key"]
        and (_rank(found[1], subject) == _rank(found[0], subject))
    ):
        raise ValueError(
            f"{subject!r} names more than one thing; give one of: "
            + ", ".join(r["key"] for r in found[:10])
        )
    if found:
        node = found[0]
        level = level_of(node["label"])
        about = {
            "key": node["key"],
            "name": node["name"],
            "level": level,
            "kind": node["label"],
        }
    else:
        flow = [c for c in cards if c["id"] == subject]
        if not flow:
            raise ValueError(
                f"no area, part, contract, table, column or flow named {subject!r}"
            )
        node, level = None, "flow"
        about = {"key": subject, "name": flow[0]["flow"], "level": "flow"}
    if level == "data" and kind in ("range", "input"):
        raise Unsupported(
            f"{kind} is about what code answers or takes; for data say effects, "
            "failure or order (how it is written), or state it on the code that "
            "answers from the data"
        )
    if level == "data" and kind == "shape":
        raise Unsupported(
            "shape of data: give the new header of the record or type that "
            "holds the data, on that declaration"
        )
    writers = readers = ()
    files = set()
    contract = None
    if level == "flow":
        held = [(c, "is it") for c in cards if c["id"] == subject]
    else:
        if level in ("area", "part"):
            parts = (
                await _ids(read, _AREA_PARTS, id=node["id"])
                if level == "area"
                else [node["id"]]
            )
            files = {
                row["file"] for row in await read(_PART_FILES, ids=parts) if row["file"]
            }
        elif level == "contract":
            contract = node["name"]
        else:
            writers = await _code_of(read, _WRITERS, node["id"])
            readers = await _code_of(read, _READERS, node["id"])
        held = held_flows(
            cards,
            level,
            files=files,
            contract=contract,
            readers=readers,
            writers=writers,
        )
    serving = [c for c, role in held if role not in ("sends to it", "reads it")]
    lands = defaultdict(set)  # function id -> flow ids it carries the change for
    why = {}
    needs = None
    if level == "data":
        for c, role in held:
            for n in set(c.get("nodes") or ()) & set(writers):
                lands[n].add(c["id"])
        for n in writers:
            lands.setdefault(n, set())
            why[n] = "writes it"
    elif kind == "shape":
        names = sorted(
            {contract}
            if contract
            else {c["start"]["contract"] for c in serving if c["start"].get("contract")}
        )
        ids = await read(_CONTRACT_IDS, names=names) if names else []
        for row in await read(_CARRIED, ids=[r["id"] for r in ids]):
            lands[row["id"]].update(
                c["id"]
                for c in serving
                if c["start"].get("contract") == row["contract"]
            )
            why[row["id"]] = f"{row['contract']} carries it ({row['direction']})"
        needs = (
            "each step needs the type's new header (signature) or members, so "
            "the engine can tell which users break"
        )
    elif kind == "effects":
        nodes = sorted({n for c in serving for n in c.get("nodes") or ()})
        holders = set()
        for at in range(0, len(nodes), 500):
            holders |= set(await _ids(read, _EFFECT_HOLDERS, ids=nodes[at : at + 500]))
        for c in serving:
            mine = set(c.get("nodes") or ()) & holders
            for n in mine:
                lands[n].add(c["id"])
                why[n] = "writes or sends in the flow"
            if not mine and c.get("start_node"):
                # A flow that writes and sends nothing yet: what it starts
                # to write or send is written where it starts.
                lands[c["start_node"]].add(c["id"])
                why[c["start_node"]] = (
                    "starts the flow, which writes and sends nothing yet"
                )
    else:
        for c in serving:
            if c.get("start_node"):
                lands[c["start_node"]].add(c["id"])
                why[c["start_node"]] = "starts the flow"
    declared = await _declarations(read, lands)
    functions = []
    for n, flows in lands.items():
        d = declared.get(n)
        if not d or not d["key"]:
            continue
        functions.append(
            {
                "key": d["key"],
                "name": d["name"],
                "at": f"{d['file']}:{d['line']}" if d["line"] else d["file"],
                "why": why.get(n),
                "flows": sorted(flows),
            }
        )
    functions.sort(key=lambda f: (f["at"] or "", f["key"]))
    # Statements name data as the code names it (``statements.names_data``).
    data = about["name"] if level == "data" else None
    if kind == "effects" and data is None:
        # An effects step names the data whose writing changes; only the
        # person knows which, so the steps ask for it.
        needs = (
            "each step needs data: the fields, columns, tables or keys whose "
            "writing changes"
        )
    steps = [
        {
            "op": "modify",
            "aspect": "behaviour",
            "target": f["key"],
            "exactly": [statement(kind, data, part)],
        }
        for f in functions
    ]
    return {
        "subject": about,
        "kind": kind,
        "flows": [
            {
                "id": c["id"],
                "flow": c["flow"],
                "role": role,
                "start": c["start"].get("at"),
            }
            for c, role in sorted(held, key=lambda x: (x[1], x[0]["id"]))
        ],
        "functions": functions,
        "steps": steps,
        "needs": needs,
    }


def roll_down_text(result):
    """``roll_down`` as text: the subject, the flows it holds, then each
    function with the statement it takes."""
    about = result["subject"]
    lines = [
        (
            f"{result['kind']} on {about['level']} {about['name']}: "
            f"{len(result['flows'])} flows, {len(result['functions'])} functions "
            "take the statement."
        )
    ]
    if result["flows"]:
        lines.append("Flows:")
        for f in result["flows"]:
            lines.append(f"  {f['flow']} ({f['role']}, starts {f['start']})")
    if result["functions"]:
        lines.append("Functions:")
        for f, step in zip(result["functions"], result["steps"]):
            said = ", ".join(
                f"{k}={v}" for k, v in step["exactly"][0].items() if k != "kind"
            )
            lines.append(
                f"  {f['name']} {f['at']}: {result['kind']}"
                + (f" ({said})" if said else "")
                + (f", {f['why']}" if f.get("why") else "")
                + (f", in {len(f['flows'])} flows" if f["flows"] else "")
            )
    else:
        lines.append(
            "No function takes it: the graph reads no code that "
            + ("serves or writes it." if result["flows"] else "runs in it.")
        )
    if result.get("needs"):
        lines.append(f"Still needed: {result['needs']}.")
    lines.append(
        "Add these as plan steps (editPlan steps) to plan the change at function "
        "level; the statements then reach the clients and readers further away."
    )
    return "\n".join(lines)
