"""Flows: what one part of the system does, step by step.

A flow starts at an entry and follows the calls it makes inside its own
part. An entry is a declaration that handles a route or method, consumes a
message, or that nothing in the graph calls (a process start, a callback
handed to a framework, or code whose caller the graph does not know). Along
the way each declaration contributes its steps, read from links the graph
already holds:

- ``reads`` / ``writes``: a table, with the columns read or written;
- ``checks``: a call whose answer or failure a branch tests (``decides`` on
  the CALLS link), and whether the branch stops there;
- ``requests`` / ``sends``: a contract it requests or a message it
  publishes, joined to the code that handles it (and the part that code
  is in) when the graph knows one, so a flow leads on into the next;
- ``setting``: an environment variable it reads;
- ``takes`` / ``answers``: the request and response types its route
  carries.

Steps are ordered the way the code runs them: by the line of each call on
the way down, then by the step's own line, with a check placed after the
steps of the call it tests. A flow's ``signature`` is its set of steps
without places, so two versions of a flow can be compared step by step.

Nothing here knows a language, framework or library: every step is a link
type of the graph, the same for Python, Go, TypeScript and JavaScript.

With a plan, each step and each flow takes the plan's colour: ``red`` (it
needs a person: open, missing, unplanned), ``indigo`` (the plan changes it)
or ``grey`` (settled), and code the plan adds inside a flow is drawn as a
planned step where it goes.
"""

from deepthought.core.source_roles import source_roles

FLOW_FORMAT = "deepthought.view.flows/1"
CALL_DEPTH = 6
FLOWS_KEPT = 40
STEPS_KEPT = 40
LAST = 10**9

# How each link reads as a step.
STEP_OF = {
    "READS": "reads",
    "READS_COLUMN": "reads",
    "WRITES": "writes",
    "WRITES_COLUMN": "writes",
    "REQUESTS": "requests",
    "PUBLISHES": "sends",
    "READS_ENV": "setting",
}
ANSWERED_BY = {"REQUESTS": "HANDLES", "PUBLISHES": "CONSUMES"}

# Plan roles by the colour they are drawn in (docs/plan-vocabulary.md).
TONE_OF = {
    **dict.fromkeys(("gap", "missing", "unplanned", "open"), "red"),
    **dict.fromkeys(("edit", "change", "added", "removed", "changed"), "indigo"),
    **dict.fromkeys(("covered", "not_affected", "done"), "grey"),
}
TONES = ("red", "indigo", "grey")

FLOWS_QUERY = f"""
MATCH (e:Symbol {{repo_url:$repo_url, snapshot_id:$snapshot_id}})
WHERE e.file_path IN $files AND (e:Function OR e:Method)
OPTIONAL MATCH (e)-[h:HANDLES|CONSUMES]->(k:Contract)
OPTIONAL MATCH (k)-[c:CARRIES]->(ty) WHERE c.file_path IN $files
WITH e, h, k, collect(CASE WHEN ty IS NULL THEN null ELSE
  {{direction: c.direction, name: coalesce(ty.display_name, ty.name),
    file: ty.file_path, line: ty.start_line}} END) AS carries
WITH e, collect(CASE WHEN k IS NULL THEN null ELSE
  {{relation: type(h), id: k.qualified_name,
    name: coalesce(k.display_name, k.name), line: h.line,
    carries: [x IN carries WHERE x IS NOT NULL]}} END) AS triggers
WITH e, [x IN triggers WHERE x IS NOT NULL] AS triggers
WHERE size(triggers) > 0
   OR NOT EXISTS {{ MATCH ()-[:CALLS|DISPATCHES_TO|REFERENCES_FUNCTION]->(e) }}
MATCH p = (e)-[:CALLS|DISPATCHES_TO*0..{CALL_DEPTH}]->(s:Symbol)
WHERE all(n IN nodes(p) WHERE n.file_path IN $files)
WITH e, triggers, s, p ORDER BY length(p)
WITH e, triggers, s,
     collect([r IN relationships(p) | coalesce(r.line, 0)])[0] AS order
OPTIONAL MATCH (s)-[r:READS|WRITES|READS_COLUMN|WRITES_COLUMN|REQUESTS|PUBLISHES|READS_ENV|CALLS]->(x)
WHERE type(r) <> 'CALLS' OR r.decides IS NOT NULL
OPTIONAL MATCH (t:Contract)-[:HAS_COLUMN]->(x)
OPTIONAL MATCH (o:Symbol)-[a:HANDLES|CONSUMES]->(x)
WHERE $answered[type(r)] = type(a)
WITH e, triggers, s, order, r, x, t, collect(CASE WHEN o IS NULL THEN null ELSE
  {{id: o.qualified_name, name: coalesce(o.display_name, o.name),
    file: o.file_path, line: o.start_line}} END)[0] AS answer
WITH e, triggers, s, order, collect(CASE WHEN r IS NULL THEN null ELSE
  {{relation: type(r), line: r.line, decides: r.decides,
    id: x.qualified_name, name: coalesce(x.display_name, x.name),
    table: CASE WHEN t IS NULL THEN null ELSE
      {{id: t.qualified_name, name: coalesce(t.display_name, t.name)}} END,
    answer: answer}} END) AS effects
OPTIONAL MATCH (s)-[:HAS_UNRESOLVED_CALL]->(u)
WITH e, triggers, s, order, effects, count(u) AS unresolved
RETURN e.qualified_name AS entry, coalesce(e.display_name, e.name) AS entry_name,
  e.file_path AS entry_file, e.start_line AS entry_line, triggers,
  {{id: s.qualified_name, name: coalesce(s.display_name, s.name),
    file: s.file_path, start: s.start_line, end: s.end_line}} AS code,
  order, [x IN effects WHERE x IS NOT NULL] AS effects, unresolved
LIMIT 20000
"""


def _tail(name):
    """A declaration's own name, without its owner (``Store.Load``: Load)."""
    return (name or "").rsplit(".", 1)[-1]


def _column(name):
    return (name or "").rsplit(".", 1)[-1]


def _steps(code, order, effects):
    """The steps one declaration of a flow contributes."""
    steps = []
    tables = {}
    for effect in effects:
        relation = effect["relation"]
        line = effect.get("line") or code.get("start")
        if relation == "CALLS":
            decides = effect.get("decides") or ""
            what, _, stops = decides.partition(":")
            steps.append(
                {
                    "kind": "checks",
                    "target": _tail(effect.get("name")),
                    "detail": "fails" if what == "failure" else "answer",
                    "stops": stops == "stops",
                    "ids": [effect.get("id")],
                    "line": line,
                    # The branch runs after the call returns.
                    "key": order + [line, LAST],
                }
            )
            continue
        kind = STEP_OF[relation]
        if relation in ("READS", "WRITES", "READS_COLUMN", "WRITES_COLUMN"):
            table = effect.get("table") or (
                None
                if relation.endswith("_COLUMN")
                else {"id": effect.get("id"), "name": effect.get("name")}
            )
            if table is None:
                continue
            slot = tables.setdefault(
                (kind, table["id"]),
                {
                    "kind": kind,
                    "target": table["name"],
                    "columns": [],
                    "ids": [table["id"]],
                    "line": line,
                    "key": order + [line],
                },
            )
            slot["line"] = min(slot["line"], line)
            slot["key"] = order + [slot["line"]]
            if relation.endswith("_COLUMN"):
                column = _column(effect.get("name"))
                if column not in slot["columns"]:
                    slot["columns"].append(column)
                slot["ids"].append(effect.get("id"))
            continue
        step = {
            "kind": kind,
            "target": effect.get("name"),
            "ids": [effect.get("id")],
            "line": line,
            "key": order + [line],
        }
        if effect.get("answer"):
            step["to"] = effect["answer"]
        steps.append(step)
    for slot in tables.values():
        slot["columns"].sort()
        slot["detail"] = ", ".join(slot.pop("columns")) or None
        steps.append(slot)
    for step in steps:
        step["file"] = code.get("file")
        step["within"] = code.get("name")
    return steps


def signature_of(step):
    """A step without its place: what two versions of a flow compare."""
    words = [step["kind"], step.get("target") or ""]
    if step.get("detail"):
        words.append(f"({step['detail']})")
    if step.get("stops"):
        words.append("stops")
    return " ".join(words)


def _tone(roles):
    for tone in TONES:
        if any(TONE_OF.get(r) == tone for r in roles):
            return tone
    return None


def assemble_flows(repo_url, snapshot_id, component, rows, places=None):
    """The flows of one component from the rows of ``FLOWS_QUERY``.

    ``places`` are a plan's places (role, file, line, name, endpoint id),
    as the other views take them; each step and flow takes their colour."""
    flows = {}
    for row in rows:
        entry = row["entry"]
        flow = flows.setdefault(
            entry,
            {
                "id": entry,
                "name": row["entry_name"],
                "file": row["entry_file"],
                "line": row["entry_line"],
                "triggers": [
                    {k: t.get(k) for k in ("relation", "id", "name", "line")}
                    for t in row["triggers"]
                ],
                "carries": [c for t in row["triggers"] for c in t.get("carries") or []],
                "code": {},
                "steps": [],
                "unresolved": 0,
            },
        )
        code = row["code"]
        if code["id"] in flow["code"]:
            continue
        flow["code"][code["id"]] = code
        flow["unresolved"] += row.get("unresolved") or 0
        flow["steps"].extend(_steps(code, row.get("order") or [], row["effects"]))

    out = []
    for flow in flows.values():
        steps = list(flow["steps"])
        for carried in flow.pop("carries"):
            direction = carried.get("direction")
            if direction not in ("request", "response"):
                continue
            steps.append(
                {
                    "kind": "takes" if direction == "request" else "answers",
                    "target": carried.get("name"),
                    "ids": [],
                    "file": carried.get("file"),
                    "line": carried.get("line"),
                    "within": flow["name"],
                    "key": [-1] if direction == "request" else [LAST, LAST],
                }
            )
        # The same step reached twice (an interface method and the
        # implementation it dispatches to, both called on one line) is
        # drawn once, where the code first reaches it.
        ordered = []
        kept = set()
        for step in sorted(
            steps, key=lambda s: (s["key"], s["kind"], s["target"] or "")
        ):
            sig = (signature_of(step), step.get("file"), step.get("line"))
            if sig in kept:
                continue
            kept.add(sig)
            ordered.append(step)
        triggered = bool(flow["triggers"])
        # An entry nothing calls and that does nothing the graph can see is
        # not a flow: a helper whose caller is unknown, or a test.
        if not triggered and not ordered:
            continue
        if "test" in source_roles(flow["file"]):
            continue
        flow["steps"] = ordered
        out.append(flow)

    if places:
        _mark(out, places)
    for flow in out:
        flow["signature"] = sorted(
            {signature_of(s) for s in flow["steps"] if s["kind"] != "planned"}
        )
        flow["left_out"] = max(0, len(flow["steps"]) - STEPS_KEPT)
        flow["steps"] = flow["steps"][:STEPS_KEPT]
        for step in flow["steps"]:
            step.pop("key", None)
        code = flow.pop("code")
        flow["code"] = len(code)
    out.sort(
        key=lambda f: (
            TONES.index(f["plan"]) if f.get("plan") in TONES else len(TONES),
            not f["triggers"],
            f["triggers"][0]["name"] if f["triggers"] else f["name"] or "",
            f["file"] or "",
            f["line"] or 0,
        )
    )
    view = {
        "format": FLOW_FORMAT,
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "component": component,
        "flows": out[:FLOWS_KEPT],
        "left_out": max(0, len(out) - FLOWS_KEPT),
    }
    if places is not None:
        view["plan"] = {
            tone: sum(1 for f in out if f.get("plan") == tone) for tone in TONES
        }
    return view


def line_of(place):
    """A plan place's line; for new code, the line it goes at."""
    return place.get("line") if place.get("line") is not None else place.get("at")


def _mark(flows, places):
    """Give each step and flow the colour of the plan places in it, and
    draw code the plan adds as a planned step after the declaration it
    goes into."""
    for flow in flows:
        roles = []
        added = []
        for place in places:
            role = place.get("role")
            if role not in TONE_OF:
                continue
            file = place.get("file")
            # New code has no line of its own: ``at`` is where it goes.
            line = line_of(place)
            place_id = (place.get("endpoint") or {}).get("id")
            hit = False
            # New code is drawn as a step of its own; it does not change
            # the step already on its line.
            for step in flow["steps"] if role != "added" else ():
                if (place_id and place_id in step.get("ids", ())) or (
                    file and file == step.get("file") and line == step.get("line")
                ):
                    step.setdefault("plan_roles", []).append(role)
                    hit = True
            inside = next(
                (
                    c
                    for c in flow["code"].values()
                    if file
                    and file == c.get("file")
                    and line is not None
                    and (c.get("start") or 0) <= line <= (c.get("end") or 0)
                ),
                None,
            )
            if inside is None and not hit:
                continue
            roles.append(role)
            if role == "added" and inside is not None:
                added.append((inside, place))
        for inside, place in added:
            # After the declaration's own steps up to the line the new code
            # goes at (all of them when it has none), before the answer.
            at = line_of(place)
            own = [
                i
                for i, s in enumerate(flow["steps"])
                if s.get("within") == inside.get("name")
                and s["kind"] not in ("takes", "answers")
            ]
            before = [
                i for i in own if at is None or (flow["steps"][i]["line"] or 0) <= at
            ]
            last = max(before or own or [len(flow["steps"]) - 1])
            if own and not before:
                last = min(own) - 1
            flow["steps"].insert(
                last + 1,
                {
                    "kind": "planned",
                    "target": place.get("name"),
                    "ids": [],
                    "file": place.get("file"),
                    "line": line_of(place),
                    "within": inside.get("name"),
                    "reason": place.get("reason"),
                    "plan_roles": ["added"],
                },
            )
        for step in flow["steps"]:
            tone = _tone(step.pop("plan_roles", []))
            if tone:
                step["plan"] = tone
        tone = _tone(roles)
        if tone:
            flow["plan"] = tone
            flow["plan_counts"] = {
                t: sum(1 for r in roles if TONE_OF.get(r) == t) for t in TONES
            }
