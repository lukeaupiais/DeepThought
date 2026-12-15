"""What exactly a step changes where its code is shared: the plan's statements.

A step that changes the behaviour of code other files use (a seam: a
function, method or record with users elsewhere) says what exactly changes
there, as one or more statements. Each statement kind names the links the
change travels along, so the graph can list the places it reaches; a step
that says none of them is asked "what exactly?" instead of being added.

- ``shape``: a parameter, result or member is added, removed or retyped.
  Given as the new header (``signature``) or the record's members, and
  handled as every other header change (``plan_shape``).
- ``range``: what it returns or answers now means something else or covers
  more or less (results capped, a new case possible). Reaches the clients
  of the contracts it serves or reaches within two calls, else its callers.
- ``check``: a check it makes is added, removed or moved. Reaches the code
  that reads what it writes (fields, columns, configuration), the clients
  of the contracts it serves, else its callers.
- ``input``: it needs more from what it is given. Reaches its callers, and
  theirs through callers that only pass the value on, three calls deep.
- ``every``: the same change applies to every user of one shared
  declaration (``of``). Reaches every other user of it.
- ``same``: its users see no difference. Needs ``why``; reaches nothing
  more than the step already reaches.

The places a statement reaches are not changes: each needs a decision (a
step, or not affected with a reason), group by group. The plan is green
when no step is vague where code is shared and every place a statement
reaches is decided.

Every rule reads only link types (CALLS with its ``value_from``,
HANDLES/PUBLISHES, REQUESTS/CONSUMES, READS_*/WRITES_*, CONTAINS) and the
statement; never names, so it works the same in every focus language.
"""

from __future__ import annotations

import re

KINDS = ("shape", "range", "check", "input", "every", "same")
# Statements that reach places of their own.
REACHING = ("range", "check", "input", "every")

FUNCTION_KINDS = ("Function", "Method", "Constructor", "StaticMethod")

# How far ``input`` follows callers that only pass the value on.
_INPUT_DEPTH = 3

_NODE = (
    "elementId(d) AS id, coalesce(d.file_path, d.path) AS file, "
    "d.name AS name, d.kind AS kind"
)

# Facts about the code a step changes that say whether it is a seam and
# which statements are likely: users in other files, contracts it serves or
# reaches within two calls, data it writes, whether its body refuses
# (throws, raises, panics, returns an error), and its parameters.
FACTS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "OPTIONAL MATCH (u)-[:CALLS|READS_FIELD|WRITES_FIELD|REFERENCES_FUNCTION|"
    "SIGNATURE_USES|USES_TYPE]->(x) "
    "WHERE u.repo_url = $repo_url AND u.snapshot_id = $snapshot_id "
    "AND coalesce(u.file_path, u.path) <> x.file_path "
    "WITH x, count(DISTINCT u) AS users, "
    "count(DISTINCT coalesce(u.file_path, u.path)) AS user_files "
    "OPTIONAL MATCH (h)-[:CALLS*0..2]->(x) "
    "WHERE h.repo_url = $repo_url AND h.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (h)-[:HANDLES|PUBLISHES]->(c:Contract) "
    "WITH x, users, user_files, count(DISTINCT c) AS contracts "
    "OPTIONAL MATCH (x)-[:WRITES_FIELD|WRITES_COLUMN|SETS_CONFIG]->(v) "
    "WITH x, users, user_files, contracts, count(DISTINCT v) AS writes "
    "OPTIONAL MATCH (x)-[:CONTAINS]->(m) "
    "RETURN elementId(x) AS id, x.name AS name, x.kind AS kind, "
    "x.file_path AS file, x.signature AS signature, x.source_code AS code, "
    "users, user_files, contracts, writes, "
    "count(DISTINCT CASE WHEN m:Field THEN m END) AS fields, "
    "count(DISTINCT CASE WHEN m.kind IN $function_kinds THEN m END) AS functions"
)

_CLIENTS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (h)-[:CALLS*0..2]->(x) "
    "WHERE h.repo_url = $repo_url AND h.snapshot_id = $snapshot_id "
    "MATCH (h)-[:HANDLES|PUBLISHES]->(c:Contract)<-[r:REQUESTS|CONSUMES]-(d) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN DISTINCT c.name AS via, r.line AS line, " + _NODE
)

_CALLERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION]->(x) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN DISTINCT x.name AS via, k.line AS line, k.value_from AS value_from, "
    "elementId(x) AS callee, " + _NODE
)

_READERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (x)-[:WRITES_FIELD|WRITES_COLUMN|SETS_CONFIG]->(v) "
    "MATCH (d)-[k:READS_FIELD|READS_COLUMN|READS_CONFIG]->(v) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids "
    "RETURN DISTINCT v.name AS via, k.line AS line, " + _NODE
)

_USERS_OF = (
    "UNWIND $of AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION|READS_FIELD|WRITES_FIELD|"
    "READS_COLUMN|WRITES_COLUMN|READS_CONFIG]->(t) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids "
    "RETURN DISTINCT t.name AS via, k.line AS line, " + _NODE
)

_REFUSAL = re.compile(
    r"\b(throw|raise|panic)\b|return\s+[^;\n]*\b(err|error|Error|Exception)\b"
)


def parse(exactly):
    """The statements a step makes, each ``{"kind", "part", "of", "why"}``;
    a string is a kind alone. Raises ValueError naming what is missing."""
    if exactly in (None, "", []):
        return []
    items = exactly if isinstance(exactly, (list, tuple)) else [exactly]
    out = []
    for item in items:
        one = {"kind": item} if isinstance(item, str) else dict(item or {})
        kind = str(one.get("kind") or "").strip().lower()
        if kind not in KINDS:
            raise ValueError(
                f"exactly: kind is one of {', '.join(KINDS)} (got {kind or 'none'})"
            )
        one["kind"] = kind
        if kind == "same" and not str(one.get("why") or "").strip():
            raise ValueError(
                "exactly same needs why: why every user of it sees no difference"
            )
        if kind == "every" and not one.get("of"):
            raise ValueError(
                "exactly every needs of: the shared declaration whose every "
                "user the change applies to"
            )
        out.append({k: v for k, v in one.items() if v not in (None, "", [])})
    return out


def records(facts):
    """The declarations of ``facts`` that are records: they hold members
    and no code of their own (a struct, interface, type, data class), so
    the only thing a step can change there is their members."""
    return [f for f in facts if (f.get("fields") or 0) > 0 and not f.get("functions")]


def record_question(names):
    """What a step on a record without its members is asked."""
    return (
        f"{', '.join(names)} hold(s) members and no code of their own, so what "
        "changes there is the members: give the record's new header in "
        "signature (every member, the new and changed ones included), and the "
        "engine lists the code that copies or builds it. Where the members "
        "stay but what one accepts changes (a check on it, a wider type), "
        "say check or range instead; a record nothing changes in needs no "
        "step."
    )


def seams(facts):
    """The declarations of ``facts`` that other files use."""
    return [f for f in facts if (f.get("users") or 0) > 0]


def _likely(f):
    """The statements the code suggests for one seam, most likely first."""
    out = []
    if f.get("contracts"):
        out.append(f"range (it answers {f['contracts']} endpoint(s) or topic(s))")
    if f.get("writes") and _REFUSAL.search(f.get("code") or ""):
        out.append("check (it refuses some cases and writes data others read)")
    if f.get("kind") in FUNCTION_KINDS and "(" in (f.get("signature") or "()"):
        sig = f.get("signature") or ""
        if sig[sig.find("(") + 1 :].lstrip()[:1] not in (")", ""):
            out.append("input (if it now needs more from what it is given)")
    out.append("same (if no user sees a difference)")
    return out


def question(facts):
    """What a vague step at a seam is asked: what exactly changes there."""
    lines = []
    for f in seams(facts)[:6]:
        lines.append(
            f"{f['name']} ({f['users']} user(s) in {f['user_files']} other "
            f"file(s)): likely {'; or '.join(_likely(f))}"
        )
    return (
        "What exactly changes? This step changes code other files use: "
        + " | ".join(lines)
        + '. Add exactly=[{"kind": ..., "part": name (when the step names '
        'several), "why": ...}] with one statement per changed seam: shape '
        "(a parameter, result or member changes: give the new header in "
        "signature, or the record's members), range (what it returns or "
        "answers now means something else or covers more or less), check (a "
        "check it makes is added, removed or moved), input (it needs more "
        "from what it is given), every (the change applies to every user of "
        "one shared declaration: give of), same (no user sees a difference: "
        "give why). Each statement lists the places it reaches, by group, "
        "to decide."
    )


async def _rows(tx, query, **params):
    result = await tx.run(query, params)
    return [r.data() async for r in result]


async def reached(tx, statement, ids, of_ids, repo_url, snapshot_id):
    """The places one statement reaches from the declarations ``ids``
    (element ids), each ``{"id", "file", "line", "name", "via"}``."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
    kind = statement["kind"]
    ids = sorted(ids)
    if not ids or kind not in REACHING:
        return []
    if kind == "every":
        return await _rows(tx, _USERS_OF, of=sorted(of_ids), ids=ids, **scope)
    if kind == "input":
        out, seen, frontier = [], set(ids), ids
        for _ in range(_INPUT_DEPTH):
            rows = await _rows(tx, _CALLERS, ids=frontier, **scope)
            nxt = set()
            for r in rows:
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                out.append(r)
                # A caller that hands one of its own parameters on gets
                # the value from its callers: they are reached too.
                if any(
                    re.search(r"(^|[:,])p\d", str(v)) for v in r.get("value_from") or ()
                ):
                    nxt.add(r["id"])
            frontier = sorted(nxt)
            if not frontier:
                break
        return out
    rows = await _rows(tx, _CLIENTS, ids=ids, **scope)
    if kind == "check":
        rows += await _rows(tx, _READERS, ids=ids, **scope)
    if not rows:
        rows = await _rows(tx, _CALLERS, ids=ids, **scope)
    return rows
