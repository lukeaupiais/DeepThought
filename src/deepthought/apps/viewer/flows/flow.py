"""Flows: what one part of the system does, step by step.

A flow starts at an entry and follows the calls it makes, inside its
process and its instantiation, the same walk every flow is read with
(``query.shape.steps.component_rows``, ``query.shape.walk``). An entry is a
declaration of the part that handles a route or method, consumes a
message, or that nothing outside test code calls (a process start, a
callback handed to a framework, or code whose caller the graph does not
know). Along the way each declaration contributes its steps, read from
links the graph already holds:

- ``reads`` / ``writes``: a table, with the columns read or written;
- ``checks``: a call's answer or failure, or a field or module value, that
  a branch tests (``decides`` on the CALLS, READS_FIELD or READS_VALUE
  link), and whether the branch stops there;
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
planned step where it goes. When the plan has a layer, each flow also
carries what the layer does to its behaviour (``query.shape.compare``):
``proven``, ``added`` or ``removed`` flows are indigo, with the signature
lines the layer adds and removes; ``blind`` and ``look here`` flows are red,
because a person has to read them.
"""

from deepthought.core.source_roles import source_roles

FLOW_FORMAT = "deepthought.view.flows/1"
FLOWS_KEPT = 40
STEPS_KEPT = 40
LAST = 10**9

# Links that are a step where a branch tests what they give (``decides``):
# a call's answer, a field's or module value's value.
CHECK_LINKS = ("CALLS", "HAS_UNRESOLVED_CALL", "READS_FIELD", "READS_VALUE")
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

# Plan roles by the colour they are drawn in (docs/plan-vocabulary.md).
TONE_OF = {
    **dict.fromkeys(("gap", "missing", "unplanned", "open"), "red"),
    **dict.fromkeys(("edit", "change", "added", "removed", "changed"), "indigo"),
    **dict.fromkeys(("covered", "done"), "grey"),
}
TONES = ("red", "indigo", "grey")
# What a plan layer does to a flow (``query.shape.compare.MARKS``), by colour.
TONE_OF_MARK = {
    **dict.fromkeys(("proven", "added", "removed"), "indigo"),
    **dict.fromkeys(("blind", "look here"), "red"),
}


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
        if relation in CHECK_LINKS:
            decides = effect.get("decides") or ""
            what, _, stops = decides.partition(":")
            steps.append(
                {
                    "kind": "checks",
                    # A value or a library call reads better with its owner
                    # (``HourModel.Hour``, ``session.get``).
                    "target": (
                        _tail(effect.get("name"))
                        if relation == "CALLS"
                        else effect.get("name")
                    ),
                    "detail": (
                        ("missing" if what == "failure" else "value")
                        if relation in ("READS_FIELD", "READS_VALUE")
                        else ("fails" if what == "failure" else "answer")
                    ),
                    "stops": stops == "stops",
                    # The statement the code stops by, as written.
                    "stops_with": effect.get("stops_with"),
                    "ids": [effect.get("id")],
                    "line": line,
                    # The branch runs after the call returns or the value
                    # is read.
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
        if effect.get("payload_keys"):
            # The keys of the literal a message is built from: its shape.
            step["detail"] = ", ".join(effect["payload_keys"])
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
        # How it stops is behaviour too: a 404 and a 403 are different flows.
        if step.get("stops_with"):
            words.append(f"with {step['stops_with']}")
    return " ".join(words)


def _tone(roles):
    for tone in TONES:
        if any(TONE_OF.get(r) == tone for r in roles):
            return tone
    return None


def assemble_flows(repo_url, snapshot_id, component, rows, places=None, changes=None):
    """The flows of one component from its rows
    (``query.shape.steps.component_rows``).

    ``places`` are a plan's places (role, file, line, name, endpoint id),
    as the other views take them; each step and flow takes their colour.
    ``changes`` are the marked flows of the plan's layer
    (``query.shape.compare``); each flow they name carries its mark."""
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
    if changes:
        _changed(out, changes)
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


def _start_of(change):
    """The file and own name of the declaration a marked flow starts at."""
    start = change.get("start") or {}
    at = start.get("at") or ""
    file = at.rsplit(":", 1)[0] if ":" in at else at
    return file, _tail(start.get("by"))


def _changed(flows, changes):
    """Give each flow the mark the plan's layer gives it, matched by the
    declaration it starts at, and the colour of the mark where the plan's
    places give it none or a weaker one."""
    marked = {_start_of(c): c for c in changes}
    for flow in flows:
        change = marked.get((flow["file"], _tail(flow["name"])))
        if change is None:
            continue
        flow["change"] = {
            k: change[k]
            for k in (
                "mark",
                "added",
                "removed",
                "signature",
                "changed_code",
                "reads_changed_data",
                "trigger_changed",
                "blind",
            )
            if change.get(k)
        }
        tone = TONE_OF_MARK.get(change["mark"])
        held = flow.get("plan")
        if tone and (held not in TONES or TONES.index(tone) < TONES.index(held)):
            flow["plan"] = tone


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
