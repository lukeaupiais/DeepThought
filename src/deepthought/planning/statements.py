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
- ``failure``: how it fails, what it refuses, or a check it makes is
  added, removed or moved. Reaches the code that reads what it writes
  (fields, columns, tables, configuration), the clients of the contracts it
  serves, else its callers.
- ``effects``: what it writes, sends or deletes changes. Reaches the code
  that reads what it writes and the clients of the contracts it serves or
  publishes within two calls, else its callers.
- ``order``: when it runs, or what runs before it, changes. Reaches its
  callers, the code that reads what it writes and the clients of its
  contracts.
- ``input``: it needs more from what it is given. Reaches its callers, and
  theirs through callers that only pass the value on, three calls deep.

With ``part`` naming a parameter or request field (``limit``), the callers
and clients ``range`` and ``input`` reach are told apart by whether their
call gives it (``gives``: a keyword argument or a key of a literal the call
passes), so the ones that leave it out are decided as a group of their
own.
- ``every``: the same change applies to every user of one shared
  declaration (``of``). Reaches every other user of it.

Two keys narrow a grouped statement to what the rule names, so the graph
can prove the rest unaffected:
- ``answer`` (``range``): the one member of the answer that changes, as a
  dotted path from the answer (``total``, ``page.total``). A caller that
  reads only other members of what it gets back, without calling them,
  cannot see the change (``result_use.value_flow``).
- ``data`` (``failure``, ``effects``, ``order``): the data whose writing
  changes (a field, column, table or configuration key the code writes).
  Readers of the other data the code writes cannot see the change.

Shape and failure are exact: each place either reads the changed part or
handles the failure, or does not. The others change meaning, which only
the code's intent decides: their places come grouped (``TIERS``).

There is no "nothing changes" statement: whether a user sees a difference
is the graph's to answer, not the step's. Every behaviour step on shared
code reaches every user of what it changes in other files (``users``),
and the clients of the contracts it serves, as places to decide; the
statements above add the places further away that the change travels to.

The places a statement reaches are not changes: they are listed to check,
group by group, and decided change where code there changes. The plan is
green when no step is vague where code is shared and every place a step
forces has a step.

Every rule reads only link types (CALLS with its ``value_from``,
HANDLES/PUBLISHES, REQUESTS/CONSUMES, READS_*/WRITES_*, CONTAINS) and the
statement; never names, so it works the same in every focus language.
"""

from __future__ import annotations

import re

# What a step can state changes, as one precise rule each:
# - shape: a field, parameter or member is added, removed or retyped;
# - range: what it returns or holds covers more or less (a cap, can now be
#   empty or missing);
# - failure: it fails, refuses or checks differently (a new error, a new
#   refusal, a stricter or looser check);
# - effects: it now writes, sends or deletes something it did not, or no
#   longer does;
# - order: when it runs or what runs before it changes (sync to async,
#   moved before or after another write, a retry);
# - input: it needs more from what it is given;
# - every: the change applies to every user of a shared declaration.
KINDS = ("shape", "range", "failure", "effects", "order", "input", "every")
# Statements that reach places of their own. ``users``, ``seam`` and
# ``peers`` are the engine's own: every behaviour step on shared code makes
# ``users``, every step makes ``seam``, and a step that ``uses`` existing
# code makes ``peers``: the other code already using it, where the same
# thing is done today.
REACHING = (
    "users",
    "seam",
    "range",
    "failure",
    "effects",
    "order",
    "input",
    "every",
    "peers",
)

# How exactly the graph can sort the places a kind reaches. ``exact``: the
# rule names what breaks (a removed field, a new failure), so each place
# either reads it or handles it, or does not, at a line. ``grouped``: the
# rule names a change of meaning (a wider answer, a new write, a new order)
# that only the code's intent decides, so the places come in groups by how
# they use the changed thing, each with the tests that cover it.
TIERS = {
    "shape": "exact",
    "failure": "exact",
    "users": "grouped",
    "seam": "grouped",
    "range": "grouped",
    "effects": "grouped",
    "order": "grouped",
    "input": "grouped",
    "every": "grouped",
    "peers": "grouped",
}


def tier(kind):
    """``exact`` or ``grouped`` for a statement kind (see ``TIERS``)."""
    return TIERS.get(kind, "grouped")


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

# Clients of the contracts the code serves: a handler that reaches it
# within two calls, or a route whose handling runs it first as middleware
# (the HANDLES link lists the middleware declarations that run before the
# handler, whatever framework registered them), or the function such
# middleware returns, so a changed check in front of a route reaches that
# route's clients.
_CLIENTS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (h)-[:CALLS*0..2]->(x) "
    "WHERE h.repo_url = $repo_url AND h.snapshot_id = $snapshot_id "
    "WITH DISTINCT h "
    "CALL (h) { "
    "MATCH (h)-[:HANDLES|PUBLISHES]->(c:Contract) RETURN c "
    "UNION "
    "MATCH (o)-[:CONTAINS*0..1]->(h) WHERE o.qualified_name IS NOT NULL "
    "MATCH (c:Contract)<-[g:HANDLES]-() "
    "WHERE o.qualified_name IN g.middleware "
    "AND c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id RETURN c } "
    "MATCH (c)<-[r:REQUESTS|CONSUMES]-(d) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    # What the call that sends it gives (``passes``), from the call at the
    # same line.
    "OPTIONAL MATCH (d)-[s:CALLS|HAS_UNRESOLVED_CALL]->() "
    "WHERE s.line = r.line AND s.passes IS NOT NULL "
    "WITH c, r, d, head(collect(s.passes)) AS passes "
    "RETURN DISTINCT c.name AS via, r.line AS line, passes, " + _NODE
)

_CALLERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION]->(x) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN DISTINCT x.name AS via, k.line AS line, k.value_from AS value_from, "
    "k.passes AS passes, x.signature AS callee_signature, "
    "x.kind AS callee_kind, type(k) AS link, "
    "elementId(x) AS callee, " + _NODE
)

# Code that reads what the code writes: a field, a column, a table or a
# configuration key.
_READERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (x)-[:WRITES_FIELD|WRITES_COLUMN|WRITES|SETS_CONFIG]->(v) "
    "MATCH (d)-[k:READS_FIELD|READS_COLUMN|READS|READS_CONFIG]->(v) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids "
    "RETURN DISTINCT v.name AS via, k.line AS line, true AS data, " + _NODE
)


def names_data(part, name):
    """Whether a change to the data ``part`` can show in a read of the data
    ``name`` (a field, column, table or configuration key): the same name,
    one is the other's last dotted segments (``pool`` and ``DataBase.pool``),
    or one holds the other (a read of ``order`` sees a change to
    ``order.total``, and a read of ``order.total`` one to ``order``)."""
    if not part or not name:
        return False
    a, b = str(part), str(name)
    return (
        a == b
        or b.endswith("." + a)
        or a.endswith("." + b)
        or b.startswith(a + ".")
        or a.startswith(b + ".")
    )


def _split_data(rows, part):
    """Rows reached through data, split by ``part`` (a statement's
    ``data``: one name or a list): when it names at least one thing the
    code writes, the readers of the other things it writes cannot see the
    stated change and come back as cleared (their ``proven`` says why);
    otherwise every row stays."""
    parts = [p for p in (part if isinstance(part, (list, tuple)) else [part]) if p]
    data = [r for r in rows if r.get("data")]

    def named(r):
        return any(names_data(p, r["via"]) for p in parts)

    if not parts or not any(named(r) for r in data):
        return rows, []
    kept = [r for r in rows if not r.get("data") or named(r)]
    said = ", ".join(str(p) for p in parts)
    cleared = [
        {
            **r,
            "proven": f"reads {r['via']}; the step says only what it does to "
            f"{said} changes",
        }
        for r in data
        if not named(r)
    ]
    return kept, cleared


_USERS_OF = (
    "UNWIND $of AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION|READS_FIELD|WRITES_FIELD|"
    "READS_VALUE|WRITES_VALUE|READS_COLUMN|WRITES_COLUMN|READS_CONFIG]->(t) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids "
    "RETURN DISTINCT t.name AS via, k.line AS line, " + _NODE
)

# Code on the same seam as what the step changes: code that does the same
# kind of thing to the same shared thing, so a change to one usually has to
# be matched in the others. The starting set of a change is the graph's, not
# only the code the agent named. Four kinds of shared thing, each read from
# link types alone:
# - data: other code that writes the field, column, table or configuration
#   key it writes, other callers of a function through which it writes
#   stored data, and other code that reads a table or column it reads;
# - an interface: the member it implements and that member's other
#   implementations;
# - a contract it serves or publishes: other code serving or publishing it;
# - a contract it calls or consumes: the code serving it.
_SEAM = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "CALL (x) { "
    "MATCH (x)-[:WRITES_FIELD|WRITES_COLUMN|WRITES|SETS_CONFIG]->(v)"
    "<-[k:WRITES_FIELD|WRITES_COLUMN|WRITES|SETS_CONFIG]-(d) "
    # Two callers filling in the parameter of the same call pass a value,
    # they share no data: a field of a type the callee's signature names,
    # written by both while calling it, and read only by code taking that
    # type (a record that is also read elsewhere is data both change).
    "WHERE NOT EXISTS { MATCH (o)-[:CONTAINS]->(v), (g)-[:SIGNATURE_USES]->(o) "
    "WHERE (x)-[:CALLS]->(g) AND (d)-[:CALLS]->(g) AND NOT EXISTS { "
    "MATCH (r)-[:READS_FIELD]->(v) WHERE NOT (r)-[:SIGNATURE_USES]->(o) } } "
    "RETURN d, v, k, 'writes the same data' AS seam "
    "UNION "
    # Writing stored data through a function that writes it (a data-access
    # method, a query helper): other callers of that function write the
    # same rows. The function is the shared thing, so one called by many is
    # a hub like any other.
    "MATCH (x)-[:CALLS]->(v) WHERE EXISTS { MATCH (v)-[:WRITES|WRITES_COLUMN]->() } "
    "WITH DISTINCT x, v MATCH (d)-[k:CALLS]->(v) WHERE d <> x "
    "RETURN d, v, k, 'writes the same data through the same call' AS seam "
    "UNION "
    "MATCH (v)-[:DISPATCHES_TO]->(x) MATCH (v)-[k:DISPATCHES_TO]->(d) "
    "RETURN d, v, k, 'implements the same interface member' AS seam "
    "UNION "
    "MATCH (v)-[k:DISPATCHES_TO]->(x) WITH v AS d, v, k "
    "RETURN d, v, k, 'is the interface member it implements' AS seam "
    "UNION "
    "MATCH (x)-[:HANDLES|PUBLISHES]->(v:Contract)<-[k:HANDLES|PUBLISHES]-(d) "
    "RETURN d, v, k, 'serves the same contract' AS seam "
    "UNION "
    "MATCH (x)-[:REQUESTS|CONSUMES]->(v:Contract)<-[k:HANDLES|PUBLISHES]-(d) "
    "RETURN d, v, k, 'serves the contract it calls' AS seam } "
    "WITH d, v, k, seam "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids AND d.file_path IS NOT NULL "
    "AND d.kind IS NOT NULL "
    # A thing many share is a hub, not a seam: what it shares says nothing
    # about this change (see SEAM_SHARERS).
    "WITH v, seam, collect(DISTINCT {d: d, line: k.line}) AS peers "
    "WHERE size(peers) <= $most "
    "UNWIND peers AS p WITH p.d AS d, p.line AS line, v, seam "
    "RETURN DISTINCT v.name AS via, line, seam, " + _NODE
)

# The most code one shared thing (data, an interface member, a contract)
# may have besides the step's own for it to mark a seam. Replayed on 32
# commits of three untuned projects (TypeScript, Go, Python), code reached
# through things shared by at most 10 held 67 of the 69 places the
# developers also changed (14%); past 10, 2 of 31. On a large TypeScript
# project, things shared by more than 10 brought 4,500 places, none of
# them needed.
SEAM_SHARERS = 10

# Code in other files that uses what the step changes: calls it, takes it
# as a value, or reads or writes it. Type-only mentions are left out: a
# change of behaviour reaches the code that runs it, not code that names it.
_OTHER_USERS = (
    "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION|READS_FIELD|WRITES_FIELD|"
    "READS_COLUMN|WRITES_COLUMN|READS_CONFIG]->(t) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND coalesce(d.file_path, d.path) <> t.file_path "
    "AND NOT elementId(d) IN $ids "
    "RETURN DISTINCT t.name AS via, k.line AS line, type(k) AS link, " + _NODE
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
        if kind == "same":
            raise ValueError(
                "exactly: there is no same. Whether users of shared code see a "
                "difference is the graph's to answer: it lists every user of "
                "what the step changes, by group, to decide"
            )
        if kind not in KINDS:
            raise ValueError(
                f"exactly: kind is one of {', '.join(KINDS)} (got {kind or 'none'})"
            )
        one["kind"] = kind
        if kind == "every" and not one.get("of"):
            raise ValueError(
                "exactly every needs of: the shared declaration whose every "
                "user the change applies to"
            )
        if kind == "effects" and not one.get("data"):
            # A write reaches every reader of what it writes: naming which
            # data changes keeps the readers of the rest out of the plan.
            raise ValueError(
                "exactly effects needs data: the fields, columns, tables or "
                "configuration keys whose writing changes (one name or a "
                "list; a new one the code does not write yet is named too)"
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
        "say failure or range instead; a record nothing changes in needs no "
        "step."
    )


def seams(facts):
    """The declarations of ``facts`` that other files use."""
    return [f for f in facts if (f.get("users") or 0) > 0]


async def _rows(tx, query, **params):
    result = await tx.run(query, params)
    return [r.data() async for r in result]


async def reached(tx, statement, ids, of_ids, repo_url, snapshot_id, cleared=None):
    """The places one statement reaches from the declarations ``ids``
    (element ids), each ``{"id", "file", "line", "name", "via"}``. With
    ``data`` naming data the code writes, a ``failure``, ``effects`` or
    ``order`` statement says only what it does to that data changes: the
    readers of the other data it writes go to ``cleared`` instead."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
    kind = statement["kind"]
    ids = sorted(ids)
    if kind == "peers" and of_ids:
        # Code a step adds has no declaration yet: the existing users of
        # what it will use are reached whatever it is seeded from.
        return await _rows(tx, _USERS_OF, of=sorted(of_ids), ids=ids, **scope)
    if not ids or kind not in REACHING:
        return []
    if kind == "seam":
        return await _rows(tx, _SEAM, ids=ids, most=SEAM_SHARERS, **scope)
    if kind == "users":
        rows = await _rows(tx, _OTHER_USERS, ids=ids, **scope)
        return rows + await _rows(tx, _CLIENTS, ids=ids, **scope)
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
    if kind in ("failure", "effects", "order"):
        rows, outside = _split_data(
            rows + await _rows(tx, _READERS, ids=ids, **scope),
            statement.get("data"),
        )
        if cleared is not None:
            cleared += outside
    if kind == "order" or not rows:
        # What runs before or after the code is decided by its callers;
        # with no contract or data between, a changed answer or failure
        # reaches them too.
        rows += await _rows(tx, _CALLERS, ids=ids, **scope)
    return rows


def _parameter_position(signature, kind, name):
    """The position callers give the parameter ``name`` of the header
    ``signature`` at (a Python method's first parameter is its instance,
    which callers do not pass), or None when it has no such parameter."""
    from .shape import _header, _split_top

    header = _header(signature)
    if header is None:
        return None
    params = _split_top(header[1])
    if kind == "Method" and re.search(r"(^|\s)def\s", " " + header[0]):
        params = params[1:]
    for i, p in enumerate(params):
        found = re.match(r"[*.\s]*([A-Za-z_$][\w$]*)", p)
        if found and found.group(1) == name:
            return i
    return None


def gives(passes, part, signature=None, kind=None):
    """Whether a call that gives ``passes`` (``CallSite.passes``) gives
    ``part``: a parameter of the callee's header ``signature`` (by its
    position or as a keyword), a keyword argument, or a key of a literal it
    passes (its last name, ``limit`` of ``query.limit``). ``"passes"``,
    ``"omits"``, or None when that is not known (no facts, or a spread or
    splat that may give it)."""
    if not passes or not part:
        return None
    name = str(part).rsplit(".", 1)[-1]
    position = _parameter_position(signature, kind, name) if signature else None
    for token in passes:
        token = str(token)
        if (
            token == name + "="
            or token.rsplit(".", 1)[-1] == name
            or (position is not None and token == str(position))
        ):
            return "passes"
    if any(str(t) == "*" or str(t).endswith(".*") for t in passes):
        return None
    return "omits"


# What the graph cannot see for a plan: calls it could not link that may
# reach the code the steps change, and languages whose calls are not fully
# linked. A green plan lists them, so a reader knows where green rests on
# the index rather than on the code.
_BLIND_NAMED = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "WITH DISTINCT d WHERE d.name IS NOT NULL "
    "WITH d, last(split(d.name, '.')) AS short "
    "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "name: short}) "
    # A call placed outside the repository runs a library; an ambiguous
    # call that names other candidates only is decided too.
    "WHERE NOT coalesce(u.reason, '') IN $external "
    "AND (u.candidates IS NULL OR d.qualified_name IN u.candidates) "
    "RETURN d.name AS of, u.file_path AS file, u.line AS line, "
    "coalesce(u.status, 'unresolved') AS status "
    "ORDER BY file, line LIMIT $limit"
)
_BLIND_COVERAGE = (
    "MATCH (c:EdgeCoverage {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "family: 'CALLS'}) "
    "WHERE c.language IN $languages AND NOT c.status IN ['linked', 'no_sites'] "
    "RETURN DISTINCT c.language AS language, c.status AS status ORDER BY language"
)
_LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".go": "go",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}
BLIND_LIMIT = 20


def languages(files):
    """The focus languages of the given file paths, by extension."""
    out = set()
    for f in files:
        dot = str(f).rfind(".")
        if dot >= 0 and str(f)[dot:].lower() in _LANGUAGES:
            out.add(_LANGUAGES[str(f)[dot:].lower()])
    return sorted(out)


_FILES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "RETURN DISTINCT coalesce(d.file_path, d.path) AS file"
)


async def blind(tx, ids, repo_url, snapshot_id, external):
    """Calls the index could not link that are named like the code the
    plan changes (and, when ambiguous, list it as a candidate), and the
    languages of the changed files whose calls are not all linked."""
    calls = await _rows(
        tx,
        _BLIND_NAMED,
        ids=sorted(ids),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        external=sorted(external),
        limit=BLIND_LIMIT + 1,
    )
    files = [r["file"] for r in await _rows(tx, _FILES, ids=sorted(ids))]
    coverage = await _rows(
        tx,
        _BLIND_COVERAGE,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        languages=languages(files),
    )
    return {"calls": calls, "coverage": coverage}
