"""A plan checked against the code that was written, flow by flow.

A plan's layer says how each flow it reaches will change (``compare``:
what its signature gains and loses). Once the code is written and indexed
as a snapshot, the same comparison of that snapshot with the one the plan
was made on (``written_changes``) says how each flow did change. ``versus``
sets the two side by side and gives each flow one verdict:

- ``done``: the plan changes its signature and the code changes it the same
  way (the same elements gained and lost);
- ``differs``: both change it, but not the same way; what only the plan
  says and what only the code does are listed;
- ``missing``: the plan changes its signature and the code leaves it as it
  was (a forgotten step, or a decision the code did not follow);
- ``unplanned``: the code changes its signature and the plan does not
  reach the flow at all;
- ``left``: the plan only marked it to look at (look here, blind) and the
  code changed its signature.

Flows the code changes without changing their signature, which the plan
does not mark, are counted, not given a verdict: the flow does the same
things, and the declaration-level check reports the code. The verdicts roll
up like marks (``levels.roll_up`` with ``VERDICTS``), so a forgotten step
or a broken decision shows on the part, contract and data the person
approved.

Code is compared by its text digest (``source_sha256``) under the same
qualified name, so the check reads the same in every language.
"""

from __future__ import annotations

from .compare import compare
from .flows import flow_cards

VERDICTS = ("missing", "differs", "unplanned", "left", "done")
CHANGES = ("proven", "added", "removed")

_KEYS = (
    "MATCH (n) WHERE elementId(n) IN $ids "
    "RETURN elementId(n) AS id, n.qualified_name AS key, "
    "coalesce(n.name, n.qualified_name) AS name"
)

_DIGESTS = (
    "MATCH (n) WHERE n.qualified_name IN $keys "
    "RETURN n.qualified_name AS key, n.source_sha256 AS sha"
)


async def _rows(read, query, name, values):
    values = sorted(values)
    out = []
    for at in range(0, len(values), 500):
        out += await read(query, **{name: values[at : at + 500]})
    return out


async def written_changes(base_read, head_read, **options):
    """``compare`` of two snapshots: the flows the written change reaches.
    A declaration counts as changed where its text digest differs under the
    same qualified name, or only one snapshot holds it."""
    base = await flow_cards(base_read, keep_nodes=True, **options)
    head = await flow_cards(head_read, keep_nodes=True, **options)
    named = {}
    for side, read, cards in (("base", base_read, base), ("head", head_read, head)):
        ids = {n for c in cards["flows"] for n in c["nodes"]}
        named[side] = {
            r["id"]: (r["key"], r["name"])
            for r in await _rows(read, _KEYS, "ids", ids)
            if r["key"]
        }
    keys = {k for side in named.values() for k, _ in side.values()}
    digests = {}
    for side, read in (("base", base_read), ("head", head_read)):
        digests[side] = {
            r["key"]: r["sha"] for r in await _rows(read, _DIGESTS, "keys", keys)
        }
    changed = {
        k
        for k in keys
        if k not in digests["base"]
        or k not in digests["head"]
        or digests["base"][k] != digests["head"][k]
    }
    return compare(
        base,
        head,
        {i: v for i, v in named["base"].items() if v[0] in changed},
        {i: v for i, v in named["head"].items() if v[0] in changed},
    )


def element(word):
    """A signature element as a plan can state it. A check is the thing it
    tests (``checks Item.Price``): how the branch reads and what the code
    then does are written with the code, so a plan cannot give them word for
    word."""
    if word.startswith("checks "):
        return " ".join(word.split(" ", 2)[:2])
    return word


def _elements(entry):
    """(gained, lost) signature elements of a flow a change reaches, or None
    when its signature stays. An element both gained and lost (a check that
    now reads its answer another way) stays, and is in neither."""
    if not entry or entry["mark"] not in CHANGES:
        return None
    if entry["mark"] == "added":
        gained, lost = entry.get("signature") or (), ()
    elif entry["mark"] == "removed":
        gained, lost = (), entry.get("signature") or ()
    else:
        gained, lost = entry.get("added") or (), entry.get("removed") or ()
    gained = {element(w) for w in gained}
    lost = {element(w) for w in lost}
    both = gained & lost
    gained, lost = gained - both, lost - both
    return (gained, lost) if gained or lost else None


def versus(planned, written):
    """Each flow's verdict (see the module). ``planned``: ``compare`` of
    the plan layer; ``written``: ``written_changes``. Returns ``{flows,
    counts, same_signature}`` with flows strongest verdict first; each flow
    keeps ``start``, ``changed_code`` and its ``added``/``removed``
    elements (planned and written together) for ``levels.roll_up``."""
    plan = {e["id"]: e for e in planned["flows"]}
    code = {e["id"]: e for e in written["flows"]}
    out = []
    same = 0
    for key in sorted(set(plan) | set(code)):
        p, w = plan.get(key), code.get(key)
        pe, we = _elements(p), _elements(w)
        if pe is None and we is None:
            if w and w.get("mark") and not p:
                same += 1
            continue
        card = w or p
        entry = {
            "id": key,
            "flow": card["flow"],
            "start": card["start"],
            "planned": p["mark"] if p else None,
            "written": w["mark"] if w else None,
            "changed_code": sorted(
                set((p or {}).get("changed_code") or ())
                | set((w or {}).get("changed_code") or ())
            ),
        }
        gained = set()
        lost = set()
        for found in (pe, we):
            if found:
                gained |= found[0]
                lost |= found[1]
        entry["added"], entry["removed"] = sorted(gained), sorted(lost)
        if pe and we:
            if pe == we:
                entry["verdict"] = "done"
            else:
                entry["verdict"] = "differs"
                entry["planned_only"] = sorted(
                    [f"+ {x}" for x in pe[0] - we[0]]
                    + [f"- {x}" for x in pe[1] - we[1]]
                )
                entry["written_only"] = sorted(
                    [f"+ {x}" for x in we[0] - pe[0]]
                    + [f"- {x}" for x in we[1] - pe[1]]
                )
        elif pe:
            entry["verdict"] = "missing"
            entry["planned_only"] = sorted(
                [f"+ {x}" for x in pe[0]] + [f"- {x}" for x in pe[1]]
            )
        else:
            entry["verdict"] = "left" if p else "unplanned"
            entry["written_only"] = sorted(
                [f"+ {x}" for x in we[0]] + [f"- {x}" for x in we[1]]
            )
        entry["mark"] = entry["verdict"]
        out.append(entry)
    out.sort(key=lambda e: (VERDICTS.index(e["verdict"]), e["flow"] or "", e["id"]))
    return {
        "flows": out,
        "counts": {
            v: n for v in VERDICTS if (n := sum(e["verdict"] == v for e in out))
        },
        "same_signature": same,
        # For ``levels.roll_up``: flows the change reaches with no verdict.
        "unchanged": same,
    }


def versus_text(result):
    """``versus`` as text: the counts, the levels when given, then each flow
    with what only the plan says and what only the code does."""
    from .cards import levels_text

    counts = ", ".join(f"{n} {v}" for v, n in result["counts"].items())
    lines = [
        (
            f"{len(result['flows'])} flows the plan or the code changes "
            f"({counts or 'none'}); {result['same_signature']} more run changed "
            "code with the same signature."
        )
    ]
    if result.get("levels"):
        lines += ["", levels_text(result["levels"])]
    for e in result["flows"]:
        lines.append("")
        lines.append(
            f"[{e['verdict']}] {e['flow']} (plan: {e['planned'] or 'not reached'}, "
            f"code: {e['written'] or 'not changed'})"
        )
        for word, title in (
            ("planned_only", "plan only"),
            ("written_only", "code only"),
        ):
            for item in e.get(word) or ():
                lines.append(f"  {title}: {item}")
    return "\n".join(lines)
