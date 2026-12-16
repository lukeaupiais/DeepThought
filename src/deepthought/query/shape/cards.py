"""Flow cards as text: one block per flow, one line per element.

Each line says what the flow does, where (file and line, and the
declaration it happens in) and how sure the link is when a rule rather than
a compiler or indexer made it. The summary line says how many flows there
are, how many nothing in the code calls and whether any walk was cut.
"""

from __future__ import annotations

import re

_HOW = {
    "handles": "served by",
    "consumes": "consumed by",
}

_LABEL = {
    "reads": "reads",
    "checks": "checks",
    "writes": "writes",
    "sends": "sends",
    "answers": "answers",
    "takes": "takes",
    "blind": "blind",
}

_KIND_WORDS = {
    "DbTable": "table",
    "DbColumn": "column",
    "EnvironmentVariable": "env",
    "ConfigKey": "config",
    "HttpRoute": "route",
    "GrpcMethod": "RPC",
    "MessageDestination": "messages",
    "Datastore": "datastore",
}


def _kind(kind):
    return _KIND_WORDS.get(kind, kind)


def _sure(evidence):
    return "" if evidence in (None, "resolved") else f" [{evidence.replace('_', ' ')}]"


def _check(e):
    what, decides = e["what"], e["decides"] or ""
    side, _, stops = decides.partition(":")
    if e.get("link") in ("READS_FIELD", "READS_VALUE"):
        many = e.get("many")
        tested = (
            ("are" if many else "is")
            + " tested"
            + (" for nothing" if side == "failure" else "")
        )
        text = f"{'values' if many else 'value'} {what} {tested}, then the flow "
    else:
        answer = "fails or gives nothing" if side == "failure" else "answers"
        text = f"{what} {answer}, then the flow "
    text += "stops" if stops else "branches"
    if e.get("handling"):
        text += f" ({e['handling']})"
    if e.get("stops_with"):
        text += f": {e['stops_with']}"
    return text


def _line(kind, e):
    if kind == "checks":
        body = _check(e)
    elif kind == "blind":
        body = f"call {e['what']} not linked ({(e['reason'] or '?').replace('_', ' ')})"
    elif kind in ("answers", "takes"):
        body = e["what"]
    else:
        body = f"{_kind(e['kind'])} {e['what']}"
        if e.get("keys"):
            body += f" (keys {', '.join(e['keys'])})"
    where = e["at"] + (f" in {e['within']}" if e.get("within") else "")
    return f"  {_LABEL[kind]:<8} {body}  ({where}){_sure(e.get('evidence'))}"


# A stop that hands back only values already held (``return nil, err``,
# ``raise``, ``throw e``): names, no call, literal or new value.
_HANDS_BACK = re.compile(r"^(?:return|raise|throw)(?:\s+[\w.]+(?:\s*,\s*[\w.]+)*)?;?$")


def _passed_back(e):
    """A failure the flow only hands back to its caller: it decides nothing
    of its own, so the text counts it instead of listing it."""
    if e["decides"] != "failure:stops":
        return False
    if e.get("handling") == "returns the error":
        return True
    stop = e.get("stops_with")
    return bool(stop) and stop != "return" and bool(_HANDS_BACK.match(stop))


def _one_test(elements):
    """Values one condition tests together (``a.owner_id != user.id``) on
    one line: same place, same branch."""
    out, held = [], {}
    for e in elements:
        if e.get("link") not in ("READS_FIELD", "READS_VALUE"):
            out.append(e)
            continue
        key = (e["at"], e["decides"], e.get("within"), e.get("stops_with"))
        if key in held:
            held[key]["what"] += f", {e['what']}"
            held[key]["many"] = True
            continue
        held[key] = {**e}
        out.append(held[key])
    return out


def _folded(kind, elements):
    """Column elements under a table element of the same link fold into
    the table's line: ``table items (columns id, name, price)``."""
    if kind not in ("reads", "writes"):
        return [(e, None) for e in elements]
    columns = {}
    for e in elements:
        if e["kind"] == "DbColumn" and "." in (e["what"] or ""):
            table, column = e["what"].rsplit(".", 1)
            columns.setdefault(table, []).append(column)
    tables = {e["what"] for e in elements if e["kind"] == "DbTable"}
    out = []
    for e in elements:
        if e["kind"] == "DbColumn" and e["what"].rsplit(".", 1)[0] in tables:
            continue
        out.append(
            (e, sorted(columns.get(e["what"], ())) if e["kind"] == "DbTable" else None)
        )
    return out


def card_text(card, *, full=False):
    start = card["start"]
    if start["how"] == "no known caller":
        head = f"{card['flow']}: nothing in the code calls it, {start['at']}"
    else:
        head = (
            f"{card['flow']} ({_kind(start['contract_kind'])}), "
            f"{_HOW.get(start['how'], start['how'])} {start['by']}, "
            f"{start['at']}{_sure(start.get('evidence'))}"
        )
    lines = [head]
    if card["started_by"]:
        lines.append(
            "  started by "
            + "; ".join(
                f"{u['by']} ({u['how']}, {u['at']})" for u in card["started_by"]
            )
        )
    for kind in ("takes", "reads", "checks", "writes", "sends", "answers", "blind"):
        elements = card[kind]
        if kind == "checks" and not full:
            passed = [e for e in elements if _passed_back(e)]
            elements = [e for e in elements if not _passed_back(e)]
        if kind == "checks":
            elements = _one_test(elements)
        for e, columns in _folded(kind, elements):
            line = _line(kind, e)
            if columns:
                head, _, rest = line.partition("  (")
                line = f"{head} (columns {', '.join(columns)})  ({rest}"
            lines.append(line)
        if kind == "checks" and not full and passed:
            lines.append(
                f"  {'checks':<8} {len(passed)} more failures only handed back "
                "to the caller (shown with full)"
            )
    if card["continues_in"]:
        lines.append("  continues in " + ", ".join(card["continues_in"]))
    if card["shares_data_with"]:
        lines.append("  shares data with " + ", ".join(card["shares_data_with"]))
    tail = f"  {card['runs']} declarations run"
    if card.get("left_process"):
        tail += (
            f"; {card['left_process']} calls into code built for another "
            "process not followed"
        )
    if not card["complete"]:
        tail += "; the walk was cut at its size limit, so more may run"
    lines.append(tail)
    return "\n".join(lines)


def cards_text(result, *, full=False):
    flows = result["flows"]
    uncalled = sum(1 for c in flows if c["start"]["how"] == "no known caller")
    head = (
        f"{len(flows)} flows: {len(flows) - uncalled} started by a contract, "
        f"{uncalled} with effects that nothing in the code calls "
        "(started from outside, such as a screen, a job or a command, or unused)"
    )
    if result.get("uncalled_omitted"):
        head += f" ({result['uncalled_omitted']} more of those not shown)"
    cut = sum(1 for c in flows if not c["complete"])
    if cut:
        head += f"; {cut} walks cut at the size limit"
    blind = sum(1 for c in flows if c["blind"])
    head += f". {blind} flows hold calls nothing linked (blind)." if blind else "."
    return "\n\n".join([head] + [card_text(c, full=full) for c in flows])


def changes_text(result):
    """``compare.flow_changes`` as text: one block per flow a change
    reaches, strongest mark first."""
    counts = result["counts"]
    head = ", ".join(f"{n} {mark}" for mark, n in counts.items() if n)
    lines = [
        f"{len(result['flows'])} flows the change reaches ({head or 'none'}); "
        f"{result['unchanged']} unchanged."
    ]
    if result.get("levels"):
        lines += ["", levels_text(result["levels"])]
    for e in result["flows"]:
        lines.append("")
        line = f"[{e['mark']}] {e['flow']}"
        if e.get("changed_code"):
            line += ", runs changed " + ", ".join(e["changed_code"])
        if e.get("blind"):
            line += f", {e['blind']} calls nothing linked"
        lines.append(line)
        for word in ("added", "removed"):
            for item in e.get(word) or ():
                lines.append(f"  {'+' if word == 'added' else '-'} {item}")
        if e.get("signature") and e["mark"] in ("added", "removed"):
            for item in e["signature"]:
                lines.append(f"  {'+' if e['mark'] == 'added' else '-'} {item}")
        if e.get("trigger_changed"):
            lines.append(
                f"  a changed flow starts or stops sending to {e['trigger_changed']}"
            )
        if e.get("reads_changed_data"):
            lines.append(
                "  reads data a changed flow writes: "
                + ", ".join(e["reads_changed_data"])
            )
    return "\n".join(lines)


def _counted(level):
    counts = ", ".join(f"{n} {mark}" for mark, n in level["counts"].items())
    return (
        f"[{level['mark']}] {level['name'] or level['key'] or 'outside any part'}"
        + (f" ({counts})" if counts else "")
    )


def levels_text(levels):
    """``levels.roll_up`` as text, top down: the system, then each level
    with its strongest mark and counts."""
    system = levels["system"]
    lines = [
        (
            f"System: [{system['mark'] or 'unchanged'}] {system['flows']} flows "
            f"in {system['parts']} parts reached, {system['unchanged']} unchanged."
        )
    ]
    for level, title in (
        ("areas", "Areas"),
        ("parts", "Parts"),
        ("contracts", "Contracts"),
        ("data", "Data"),
        ("functions", "Changed code"),
    ):
        entries = levels.get(level) or ()
        if not entries:
            continue
        lines.append(f"{title}:")
        for entry in entries:
            line = "  " + _counted(entry)
            if entry.get("senders_changed"):
                line += ", senders change: " + ", ".join(entry["senders_changed"])
            if entry.get("changed_by"):
                line += ", changed by: " + ", ".join(entry["changed_by"])
            elif level == "data":
                line += ", written by a changed flow, read by these"
            if level == "functions":
                line += f", runs in {len(entry['flows'])} flows"
            lines.append(line)
    return "\n".join(lines)
