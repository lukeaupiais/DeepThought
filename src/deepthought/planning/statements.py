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

from ..analysis.tools.tree_sitter.syntax import argument_parameters
from ..query import blast_radius as br
from ..query.blast_radius import _is_test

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


# Code reading stored data (a table, column, datastore or configuration
# key) that the given code saves: itself or within two calls, or the code
# serving a contract it requests (another service saving what it sends).
SAVED_READERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "CALL (x) { "
    "MATCH (x)-[:CALLS*0..2]->(w)-[r:WRITES|WRITES_COLUMN|SETS_CONFIG]->(v) "
    "RETURN v, w, r "
    "UNION "
    "MATCH (x)-[:CALLS*0..2]->()-[:REQUESTS]->(:Contract)<-[:HANDLES]-(h) "
    "MATCH (h)-[:CALLS*0..2]->(w)-[r:WRITES|WRITES_COLUMN|SETS_CONFIG]->(v) "
    "RETURN v, w, r } "
    "WITH v, w, r WHERE v:DbTable OR v:DbColumn OR v:Datastore OR v:ConfigKey "
    "WITH v, collect(DISTINCT {field: r.field, line: r.line, start: w.start_line, "
    "code: w.source_code}) AS writes "
    "MATCH (d)-[k:READS|READS_COLUMN|READS_CONFIG]->(v) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $changed "
    "AND d.file_path IS NOT NULL AND d.kind IS NOT NULL "
    "RETURN DISTINCT v.name AS via, v:DbColumn AS column, writes, "
    "k.line AS line, " + _NODE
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
        "changes there is the members: name the new or changed ones in "
        "parts=[...] (a new one becomes a step adding it), or give the "
        "record's whole new header in signature, and the engine lists the "
        "code that copies or builds it. Where the members "
        "stay but what one accepts changes (a check on it, a wider type), "
        "say failure or range instead; a record nothing changes in needs no "
        "step."
    )


def seams(facts):
    """The declarations of ``facts`` that other files use."""
    return [f for f in facts if (f.get("users") or 0) > 0]


async def _rows(tx, query, **params):
    # Read node by node and kept while a read of the snapshot alone runs
    # (``blast_radius._snapshot_reads``); read as asked otherwise.
    return await br._rows(tx, query, **params)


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


def parameter_names(signature, kind=None):
    """The names a header's callers give values for: each parameter's name
    (a Python method's instance left out), and the keys a destructured
    object parameter takes (``{ a, b }: P`` gives ``a`` and ``b``)."""
    from .shape import _header, _split_top

    header = _header(signature)
    if header is None:
        return []
    params = _split_top(header[1])
    if kind == "Method" and re.search(r"(^|\s)def\s", " " + header[0]):
        params = params[1:]
    out = []
    for p in params:
        p = p.strip()
        if p.startswith("{"):
            inner = p[1 : _closing(p)]
            for key in _split_top(inner):
                found = re.match(r"\s*(?:\.\.\.)?([A-Za-z_$][\w$]*)", key)
                if found:
                    out.append(found.group(1))
            continue
        found = re.match(r"[*.&\s]*([A-Za-z_$][\w$]*)", p)
        if found and found.group(1) not in ("self", "cls"):
            out.append(found.group(1))
    return out


def _closing(text):
    depth = 0
    for i, ch in enumerate(text):
        if ch in "{([":
            depth += 1
        elif ch in "})]":
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def carrying_position(signature, kind, type_names):
    """The position of the parameter whose written type names one of
    ``type_names`` (a type or the type holding it), or None."""
    from .shape import _header, _split_top

    header = _header(signature)
    if header is None:
        return None
    params = _split_top(header[1])
    if kind == "Method" and re.search(r"(^|\s)def\s", " " + header[0]):
        params = params[1:]
    for i, p in enumerate(params):
        if any(re.search(rf"(?<![\w$]){re.escape(n)}(?![\w$])", p) for n in type_names):
            return i
    return None


# Code the plan changes that takes a record type: directly in its header,
# or through a type its header takes that has a member of that type.
TAKERS = (
    "UNWIND $types AS id MATCH (t) WHERE elementId(t) = id "
    "CALL (t) { "
    "MATCH (f)-[k:SIGNATURE_USES]->(t) WHERE 'takes' IN coalesce(k.roles, []) "
    "RETURN f, t.name AS through "
    "UNION "
    "MATCH (m)-[:USES_TYPE|SIGNATURE_USES]->(t) "
    "MATCH (p)-[:CONTAINS|HAS_FIELD|DEFINES]->(m) "
    "MATCH (f)-[k:SIGNATURE_USES]->(p) WHERE 'takes' IN coalesce(k.roles, []) "
    "RETURN f, p.name AS through } "
    "WITH f, t, through WHERE elementId(f) IN $changed "
    "RETURN DISTINCT elementId(f) AS id, f.name AS name, f.kind AS kind, "
    "f.signature AS signature, elementId(t) AS type, t.name AS type_name, through"
)

# Who calls code whose new behaviour needs an input: with what each call
# passes and where each argument's value comes from.
INPUT_CALLERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION]->(x) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND d.file_path IS NOT NULL AND d.kind IS NOT NULL "
    "RETURN DISTINCT elementId(x) AS callee, x.name AS via, k.line AS line, "
    "k.value_from AS value_from, k.passes AS passes, d.signature AS signature, "
    "d.source_code AS code, d.start_line AS start, "
    "type(k) AS link, " + _NODE
)

# The member names of record types.
MEMBERS = (
    "UNWIND $types AS t MATCH (x)-[:CONTAINS|HAS_FIELD]->(m) "
    "WHERE elementId(x) = t AND m.name IS NOT NULL "
    "RETURN DISTINCT m.name AS name"
)

# One record value written out member by member: a TS/JS object literal
# (``{a: x, b}``), a Python call or dict with keys (``R(a=x, b=y)``,
# ``{"a": x}``), a Go composite literal (``R{A: x, B: y}``).
_KEYED = re.compile(
    r"""(?:^|[\s,({\[])["']?([A-Za-z_$][\w$]*)["']?\s*(?::(?!:)|=(?![=>]))"""
)
_SHORTHAND = re.compile(r"(?:^|[{,])\s*([A-Za-z_$][\w$]*)\s*(?=,|}|$)")


def _groups(text):
    """The text inside each bracket pair (``{}``, ``()``), innermost first."""
    stack, out = [], []
    for i, ch in enumerate(text):
        if ch in "{(":
            stack.append(i)
        elif ch in "})" and stack:
            j = stack.pop()
            out.append(text[j + 1 : i])
    return out


def rebuilt_without(text, name, members):
    """Whether ``text`` builds a new value of a record type, listing its
    members one by one (at least two of ``members``), without ``name`` and
    without spreading or unpacking another value into it (``...x``,
    ``**x``): the new member is dropped there. A value passed on whole, or
    copied with a spread, keeps it. Read from the text alone, the same in
    Python, Go, TypeScript and JavaScript."""
    members = set(members or ())
    for group in _groups(text or ""):
        if re.search(r"\.\.\.|\*\*", group):
            continue
        keys = {m.group(1) for m in _KEYED.finditer(group)}
        keys |= {m.group(1) for m in _SHORTHAND.finditer(group)}
        if len(keys & members) >= 2 and name not in keys:
            return True
    return False


# The code a caller's argument comes from: calls to functions on the lines
# its value is made on (constructing a record there builds it in place).
VALUE_SOURCES = (
    "UNWIND $rows AS r MATCH (d) WHERE elementId(d) = r.id "
    "MATCH (d)-[k:CALLS]->(s) WHERE k.line IN r.lines AND elementId(s) <> r.callee "
    "AND s.file_path IS NOT NULL AND s.kind IN $function_kinds "
    "RETURN r.id AS id, elementId(s) AS source, s.name AS name ORDER BY k.line"
)


def value_lines(value_from, position):
    """The lines a call's argument at ``position`` is made on."""
    if position is None:
        return []
    for entry in value_from or ():
        at, _, sources = str(entry).partition(":")
        if at == str(position):
            return [int(t) for t in sources.split(",") if t.isdigit()]
    return []


def hands_on(value_from, position):
    """The caller's own parameter (its position) a call's argument at
    ``position`` comes from: the caller hands the value on, so its callers
    give it. None when the argument comes from no parameter of the caller."""
    for entry in value_from or ():
        at, _, sources = str(entry).partition(":")
        if at != str(position):
            continue
        for token in sources.split(","):
            if re.fullmatch(r"p\d+", token):
                return int(token[1:])
    return None


_ABSENT_TEST = (
    r"!\s*(?:[\w$]+(?:\?\.|\.))*{x}\b(?!\s*[(\[.?])"
    r"|\bnot\s+(?:[\w$]+\.)*{x}\b"
    r"|(?:!|\bnot\s+)[\w$.]+\(\s*(?:[\w$]+(?:\?\.|\.))*{x}\s*\)"
    r"|\b{x}\s*(?:===?|==|\bis\b)\s*(?:undefined|null|None|nil)\b"
)
_PRESENT_TEST = r"\b{x}\s*(?:!==?|!=|\bis\s+not\b)\s*(?:undefined|null|None|nil)\b"
_BRANCH = re.compile(r"^\s*(?:}\s*)?(?:else\s+)?(?:if|elif|unless|when)\b")
_TERNARY = r"\b{x}\s*\?(?![.?])\s*[^:]+:\s*(?P<other>[^,;)]+)"
_FALLBACK = r"\b{x}\s*(?:\?\?|\|\||\bor\b)\s*(?P<other>[^,;)\n]+)"
_OPTIONAL_CALL = r"\b{x}\s*\?\.\s*\("
_GUARD = (
    r"(?:^|[(=!,?:\s])(?:typeof\s+)?(?:[\w$]+(?:\?\.|\.))*{x}"
    r"(?:\s*(?:===?|!==?|==|!=)\s*[^&|]+?)?\s*(?P<op>&&|\band\b)"
)
_PY_TERNARY = r"\bif\s+(?:[\w$]+\.)*{x}\s+else\s+(?P<other>[^,;)\n]+)"
_DECLARES = (
    r"^\s*(?:(?:readonly|public|private|protected|static|const|let|var)\s+)*"
    r"{x}\s*\??\s*:(?!:)"
)
# Lines that name an input without running anything with it: an import, or
# the name used as a type (``<T>``, ``A | T``, ``type T``, ``as T``).
_IMPORTS = (
    r"^\s*(?:import\b|from\s+\S+\s+import\b"
    r"|export\s+(?:type\s+)?\{[^}]*\}\s*from\b)"
    r"|\brequire\s*\("
)
_AS_TYPE = (
    r"(?:(?:<|(?<!\|)\|(?!\|)|(?<!&)&(?!&))\s*"
    r"|\b(?:type|interface|extends|implements|as)\s+)(?:[\w$]+\.)*{x}\b"
)
# A member or parameter declared with the name in its type and no value:
# ``user: User;``, ``private svc: Service,``, ``rows: Row[]``.
_TYPED_MEMBER = (
    r"^\s*(?:(?:readonly|public|private|protected|static|declare)\s+)*"
    r"[\w$]+\s*[?!]?\s*:\s*[^=(]*\b{x}\b[^=(]*$"
)
_OPTIONAL_READ = r"\b{x}\s*\?\.\s*[\w$]+(?:\s*\?\.\s*[\w$]+)*"


def when_absent(text, name, first_line=1):
    """What code does when the input ``name`` is not given, read from the
    first place its text tests or uses it: ``(line, words)`` or None. A
    test for its absence gives what that branch does (returns, skips,
    fails, or its first statement); a test for its presence skips that
    branch; a fallback (``??``, ``||``, ``or``, a conditional) takes the
    other value; a guard (``x &&``, ``x and``) skips what follows; an optional call
    does nothing and an optional read gives nothing; else the first line that
    uses it, unchecked, is named. Read from the text alone,
    the same in Python, Go, TypeScript and JavaScript."""
    x = re.escape(name)
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if not re.search(rf"\b{x}\b", line):
            continue
        at = first_line + i
        if _BRANCH.match(line) or re.search(r"\bif\b", line):
            if re.search(_ABSENT_TEST.format(x=x), line):
                return at, _branch_body(lines, i)
            if re.search(_PRESENT_TEST.format(x=x), line) or re.search(
                rf"\bif\b\s*\(?\s*(?:[\w$.]+\(\s*)?(?:[\w$]+(?:\?\.|\.))*{x}"
                rf"\s*(?:\)|:|\{{|&&|\band\b)",
                line,
            ):
                return at, f"the branch at line {at} is skipped"
        found = re.search(_OPTIONAL_CALL.format(x=x), line)
        if found:
            return at, f"the call to {name} is skipped"
        found = re.search(_OPTIONAL_READ.format(x=x), line)
        if found:
            read = re.sub(r"\s+", "", found.group(0))
            return at, f"{read} gives nothing"
        found = (
            re.search(_FALLBACK.format(x=x), line)
            or re.search(_TERNARY.format(x=x), line)
            or re.search(_PY_TERNARY.format(x=x), line)
        )
        if found:
            return at, f"it falls back to {found.group('other').strip()[:80]}"
        found = re.search(_GUARD.format(x=x), line)
        if found:
            return at, f"what follows {name} {found.group('op')} is skipped"
    imported = _import_lines(text or "")
    first = next(
        (
            i
            for i, line in enumerate(lines)
            if re.search(rf"\b{x}\b", line)
            and not re.search(_DECLARES.format(x=x), line)
            and i not in imported
            and not re.search(_IMPORTS, line)
            and not re.search(_AS_TYPE.format(x=x), line)
            and not re.search(_TYPED_MEMBER.format(x=x), line)
        ),
        None,
    )
    if first is not None:
        return (
            first_line + first,
            f"it uses {name} with no check: {lines[first].strip()[:80]}",
        )
    return None


def _import_lines(text):
    """Indexes of the lines inside import statements that span lines
    (``import {\n a,\n} from 'x'``, ``from x import (\n a,\n)``)."""
    found = set()
    for m in re.finditer(
        r"^[ \t]*(?:import\s*(?:type\s*)?\{[^}]*\}|from\s+\S+\s+import\s*\([^)]*\))",
        text,
        re.MULTILINE,
    ):
        start = text.count("\n", 0, m.start())
        found.update(range(start, start + m.group(0).count("\n") + 1))
    return found


def _branch_body(lines, i):
    """What the branch opened on line ``i`` does first."""
    line = lines[i]
    head = line.rstrip()
    if head.endswith(("{", ":")) or re.search(r"\bthen\s*$", head):
        body = ""
    elif ")" in head:
        body = head.rsplit(")", 1)[1].lstrip(" {")
    else:
        body = ""
    if not body or body in ("{", "}"):
        body = next(
            (ln.strip() for ln in lines[i + 1 : i + 6] if ln.strip() not in ("", "{")),
            "",
        )
    body = body.split(";")[0].rstrip("{} ").strip()
    if re.match(r"(return|yield)\b", body):
        rest = re.sub(r"^(return|yield)\s*", "", body).strip()
        return f"it returns {rest[:80]}" if rest else "it returns early"
    if re.match(r"continue\b", body):
        return "it skips to the next item"
    if re.match(r"break\b", body):
        return "it stops the loop"
    if re.match(r"(throw|raise|panic)\b", body):
        return f"it fails: {body[:80]}"
    return f"it runs {body[:80]}" if body else "it takes another branch"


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


# Where the values a changed check is given come from. A step that adds or
# changes a check on what code is given (``failure`` with ``part`` naming
# the parameter it checks) changes nothing for callers that hand it values
# their own code builds: only values that come in from outside the code can
# now be refused. Each call's ``value_from`` says, per argument, which lines
# of the caller and which of its own parameters (``pN``) the value comes
# from; a value from a parameter comes from the caller's callers, followed
# up until it starts. It starts outside where the code is entered: a
# function that serves a contract (a route, an RPC method, a message it
# consumes, or middleware run before a route's handler), code nothing in
# the graph calls (a program's start, a script, a framework callback, an
# export), or a function handed on as a value. Read only from CALLS,
# REFERENCES_FUNCTION, DISPATCHES_TO and HANDLES/CONSUMES links, the same in
# every language.
ORIGIN_DEPTH = 6

_ORIGIN_CALLERS = (
    "UNWIND $ids AS id MATCH (x) WHERE elementId(x) = id "
    "CALL (x) { "
    "MATCH (d)-[k:CALLS|REFERENCES_FUNCTION]->(x) RETURN d, k "
    "UNION "
    "MATCH (d)-[k:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(x) RETURN d, k } "
    "WITH x, d, k WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    # A function declared inside another reads that one's names too.
    "OPTIONAL MATCH (o)-[:CONTAINS]->(d) WHERE o.kind IN $function_kinds "
    "RETURN DISTINCT elementId(x) AS callee, x.name AS via, k.line AS line, "
    "elementId(o) AS outer, o.name AS outer_name, "
    "coalesce(x.file_path, x.path) AS callee_file, x.kind AS callee_kind, "
    "x.start_line AS callee_line, "
    "k.value_from AS value_from, type(k) AS link, d.signature AS signature, "
    "d.source_code AS code, coalesce(d.source_start_line, d.start_line) AS start, "
    "d:File AS top_level, "
    # A call from a file's own lines that a route anchored to the file
    # spans (a handler written as a function literal in the registration):
    # that route's handler makes the call.
    "COLLECT { MATCH (d:File)-[h:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE h.line <= k.line <= coalesce(h.end_line, h.line) "
    "RETURN DISTINCT c.name } AS file_serves, "
    # Code handed on from the lines a route is registered on (a handler
    # passed to the registration, or to a wrapper building it there).
    "COLLECT { MATCH (rf:File {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "path: coalesce(d.file_path, d.path)})-[h:HANDLES|CONSUMES]->(c:Contract) "
    "WHERE type(k) = 'REFERENCES_FUNCTION' "
    "AND h.line <= k.line <= coalesce(h.end_line, h.line) "
    "RETURN DISTINCT c.name } AS route_serves, " + _NODE
)

# Where code is entered from outside: the contracts it serves (a handler,
# a consumer, middleware run before a route's handler) and whether any
# code in the graph calls it or hands it on.
_ORIGIN_ENTRY = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "CALL (d) { OPTIONAL MATCH (d)-[:HANDLES|CONSUMES]->(c:Contract) "
    "RETURN collect(DISTINCT c.name) AS serves } "
    # A function literal registered within the call registering a route
    # (``router.get(path, (req, res) => ...)``): the module registering it
    # HANDLES the route on the call's lines, the function serves it.
    "CALL (d) { OPTIONAL MATCH (m)-[f:REFERENCES_FUNCTION]->(d) "
    "OPTIONAL MATCH (m)-[h:HANDLES|CONSUMES]->(r:Contract) "
    "WHERE h.line <= f.line <= coalesce(h.end_line, h.line) "
    "RETURN collect(DISTINCT r.name) AS registered } "
    "RETURN id, d.qualified_name AS qualified_name, serves + registered AS serves, "
    "EXISTS { MATCH (u)-[:CALLS|REFERENCES_FUNCTION]->(d) "
    "WHERE u.repo_url = $repo_url AND u.snapshot_id = $snapshot_id } "
    "OR EXISTS { MATCH (u)-[:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(d) "
    "WHERE u.repo_url = $repo_url AND u.snapshot_id = $snapshot_id } AS called"
)

# The routes running a function first as middleware: every route's
# middleware list, read once per snapshot (``_route_guards``).
_ROUTE_MIDDLEWARE = (
    "MATCH (m:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id})"
    "<-[g:HANDLES]-() "
    "WHERE g.middleware IS NOT NULL "
    "UNWIND g.middleware AS mw "
    "RETURN collect(DISTINCT [mw, m.name]) AS pairs"
)


async def _route_guards(tx, scope):
    """``{function qualified name: [routes running it first]}``."""

    async def read():
        guards = {}
        for row in await _rows(tx, _ROUTE_MIDDLEWARE, **scope):
            for mw, name in row["pairs"]:
                guards.setdefault(mw, []).append(name)
        return guards

    return await br.snapshot_cached(
        tx, scope["repo_url"], scope["snapshot_id"], "route middleware", read
    )


ORIGIN_SERVES = "serves"
ORIGIN_UNCALLED = "uncalled"
ORIGIN_HANDED = "handed"
ORIGIN_HELD = "held"
ORIGIN_DEEP = "deep"


def _argument_sources(value_from, positions):
    """(parameters, lines, given) of the arguments a call gives at
    ``positions`` (None: every argument), from its ``value_from``: the
    caller's own parameters (``pN``) and lines their values come from, and
    whether the call gives any of them. A keyword or spread argument may be
    any position."""
    params, lines, given = set(), set(), False
    for entry in value_from or ():
        position, _, tokens = str(entry).partition(":")
        if (
            positions is not None
            and position != "*"
            and (not position.isdigit() or int(position) not in positions)
        ):
            continue
        given = True
        for token in tokens.split(","):
            if token.startswith("p") and token[1:].isdigit():
                params.add(int(token[1:]))
            elif token.isdigit():
                lines.add(int(token))
    return params, lines, given


# Names that read the code's own object: what it holds was put there by
# whatever made it, which may be outside input.
_RECEIVERS = re.compile(r"\b(self|cls|this)\s*(\.|\[)")


def _receiver(signature):
    """A Go method's receiver name (``s`` of ``func (s *Store) Get()``)."""
    found = re.match(r"\s*func\s*\(\s*([A-Za-z_]\w*)\s+[*\w.\[\]]", signature or "")
    return found.group(1) if found else None


def _takes_parameters(signature):
    """Whether a header declares parameters (a method's ``self`` aside)."""
    from .shape import _header, _split_top

    header = _header(signature or "")
    if header is None:
        return False
    params = [p.strip() for p in _split_top(header[1]) if p.strip()]
    return any(p not in ("self", "cls", "*", "/") for p in params)


def _built_here(row, lines):
    """Whether the values a call gives that come from no parameter are
    built by the caller's own code: none of the lines they come from reads
    the code's own object, the caller takes no parameter by pattern, and
    the lines are all known."""
    code, start = row.get("code"), row.get("start")
    if not lines:
        return True
    if not code or not isinstance(start, int):
        return False
    text = code.splitlines()
    receiver = _receiver(row.get("signature"))
    mine = re.compile(rf"\b{re.escape(receiver)}\s*\.") if receiver else None
    for line in lines:
        i = line - start
        if not 0 <= i < len(text):
            return False
        if _RECEIVERS.search(text[i]) or (mine and mine.search(text[i])):
            return False
    return True


_BUILT = (
    "hands {via} only values its own code builds; no outside input reaches "
    "the check from here"
)

# The calls a function makes, with what each callee's answers come from:
# a callee that reads stored data or configuration (itself or within two
# calls) answers with what is stored, and one whose return statements give
# none of its parameters with values it builds; neither hands back what it
# was given.
_ANSWERS = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[k:CALLS]->(t) "
    "RETURN id, k.line AS line, t.return_sources AS returns, "
    "EXISTS { MATCH (t)-[:CALLS*0..2]->()-[:READS|READS_COLUMN|READS_CONFIG]->(v) "
    "WHERE v:DbTable OR v:DbColumn OR v:Datastore OR v:ConfigKey "
    "OR v:EnvironmentVariable } AS stored"
)


async def _answering_rows(tx, rows, scope):
    """{caller: rows of its text whose calls all answer with values of
    their own}: every call on the line goes to code of the graph whose
    return statements give none of its parameters."""
    starts = {r["id"]: r.get("start") for r in rows if r.get("code")}
    if not starts:
        return {}
    lines = {}
    for got in await _rows(tx, _ANSWERS, ids=sorted(starts), **scope):
        start, line = starts.get(got["id"]), got.get("line")
        if not isinstance(start, int) or not isinstance(line, int):
            continue
        returns = got.get("returns")
        own = bool(got.get("stored")) or (
            returns is not None
            and not any(re.search(r"(^|[:,])p\d", str(entry)) for entry in returns)
        )
        key = (got["id"], line - start)
        lines[key] = lines.get(key, True) and own
    out = {}
    for (ident, row), own in lines.items():
        if own:
            out.setdefault(ident, set()).add(row)
    return out


# The position ``origins`` follows for what a call is made on.
RECEIVER = "R"


def _read_arguments(row, positions, params, lines, given, answering, receiver=False):
    """(parameters, held, built) of the arguments a call gives: read from
    the caller's own text (``argument_parameters``), so a value taken from
    what a call answers with values of its own is not the parameters that
    call was handed, and a value read from the code's own object is told
    apart; from ``value_from`` alone when the text cannot be read."""
    code, start, line = row.get("code"), row.get("start"), row.get("line")
    if given and code and isinstance(start, int) and isinstance(line, int):
        found = argument_parameters(
            row["file"],
            code,
            line - start,
            row.get("via") or "",
            None if positions is None else {p for p in positions if p != RECEIVER},
            answering.get(row["id"], ()),
            called_on=receiver,
        )
        if found is not None:
            held = "R" in found
            params = {p for p in found if isinstance(p, int)}
            if "S" in found:
                # Called on its own object: what that holds is what the
                # caller was called on.
                params.add(RECEIVER)
            # A name from around a function declared inside another may be
            # what the outer one was given; around a top-level function it
            # is the module's own.
            outer = "F" in found and bool(row.get("outer"))
            return params, held, not params and not held and not outer
    built = not params and (not given or _built_here(row, lines))
    return params, not params and not built, built


async def origins(
    tx,
    ids,
    positions,
    repo_url,
    snapshot_id,
    guards=None,
    depth=ORIGIN_DEPTH,
    trails=False,
):
    """Where the values a changed check in ``ids`` is given at
    ``positions`` (None: every argument) start. Returns
    ``{"entries": [...], "settled": [...]}``: each entry a place where
    outside input comes in and reaches the check (``origin`` one of
    ``ORIGIN_*``, ``serves`` the contracts it serves, ``path`` the
    functions from it to the check, ``guarded`` the first function of
    ``guards`` {id: name} the value passes on the way); each settled row a
    caller that hands the check only values its own code builds.

    ``trails``: instead of ``guarded``, each entry lists the callers each
    way to it passes (``trails``, one set of ids per way), so whether it
    passes a guard is decided after the trace for any guards: the trace
    is then the same for every set of guards."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
    guards = guards or {}
    entries, settled = {}, []
    # (function, positions wanted there, path from it to the check, guard)
    frontier = [
        (i, positions, [], frozenset() if trails else None) for i in sorted(ids)
    ]
    seen = set()
    entry_facts = {}
    outers = {}
    # Every caller the trace passes: decided by where its values start.
    visited = set()
    for level in range(depth + 1):
        if not frontier:
            break
        wanted = {}
        for ident, pos, path, guard in frontier:
            key = (ident, None if pos is None else tuple(sorted(pos, key=str)))
            if key in seen:
                continue
            seen.add(key)
            wanted.setdefault(ident, []).append((pos, path, guard))
        if not wanted:
            break
        rows = await _rows(
            tx,
            _ORIGIN_CALLERS,
            ids=sorted(wanted),
            function_kinds=list(FUNCTION_KINDS),
            **scope,
        )
        answering = await _answering_rows(tx, rows, scope)
        callers = sorted({r["id"] for r in rows if r["id"] not in entry_facts})
        if callers:
            guards_of = await _route_guards(tx, scope)
            for f in await _rows(tx, _ORIGIN_ENTRY, ids=callers, **scope):
                entry_facts[f["id"]] = {
                    **f,
                    "guards": list(guards_of.get(f["qualified_name"], ())),
                }
        nxt = []
        for ident, items in wanted.items():
            if ident in outers and not any(r["callee"] == ident for r in rows):
                # An outer function nothing calls: what it was given comes
                # from outside.
                for _pos, path, guard in items:
                    got = entries.setdefault(
                        (ident, ORIGIN_UNCALLED),
                        {
                            **outers[ident],
                            "origin": ORIGIN_UNCALLED,
                            "serves": [],
                            "path": path,
                            "guarded": None if trails else guard,
                        },
                    )
                    if trails:
                        got.setdefault("trails", []).append(guard)
                    elif not guard:
                        got["guarded"] = None
        for r in rows:
            if not r.get("file") or r["id"] in ids:
                continue
            if _is_test(r["file"]):
                continue
            facts = entry_facts.get(r["id"]) or {}
            for pos, path, guard in wanted.get(r["callee"], ()):
                here = [r.get("name") or r["file"], *path]
                if trails:
                    passed = guard | {r["id"]}
                else:
                    passed = guard or (guards.get(r["id"]) and r.get("name"))
                place = {
                    k: r.get(k) for k in ("id", "file", "name", "kind", "line", "via")
                }

                def enter(
                    origin,
                    serves=(),
                    place=place,
                    here=here,
                    passed=passed,
                    takes=(),
                    at=(),
                ):
                    got = entries.setdefault(
                        (place["id"], origin),
                        {
                            **place,
                            "origin": origin,
                            "serves": sorted(serves),
                            "path": here,
                            "guarded": None if trails else passed,
                            "params": [],
                            "lines": [],
                        },
                    )
                    if trails:
                        got.setdefault("trails", []).append(passed)
                    # Which of the entry's parameters the value comes from,
                    # and the entry's lines it is read on: what of the
                    # input reaches the check.
                    got["params"] = sorted({*got["params"], *takes}, key=str)
                    got["lines"] = sorted({*got["lines"], *at})
                    if not passed:
                        got["guarded"] = None
                    got["serves"] = sorted({*got["serves"], *serves})
                    if len(here) < len(got["path"]):
                        got["path"] = here

                if r["link"] == "REFERENCES_FUNCTION":
                    # Handed on as a value: whoever runs it (a framework, a
                    # callback's caller) gives it its arguments, from
                    # wherever they come. The code handed on is where they
                    # come in, however many places hand it on.
                    if r["callee"] in ids:
                        enter(ORIGIN_HANDED)
                    else:
                        # Handed to a route's registration (the reference
                        # is on the lines registering a route): the code
                        # handed on serves that route.
                        routed = r.get("route_serves") or ()
                        enter(
                            ORIGIN_SERVES if routed else ORIGIN_HANDED,
                            routed,
                            place={
                                "id": r["callee"],
                                "file": r.get("callee_file"),
                                "name": r.get("via"),
                                "kind": r.get("callee_kind"),
                                "line": r.get("callee_line"),
                                "via": path[0] if path else r.get("via"),
                            },
                            here=path,
                            takes=pos or (),
                        )
                    continue
                params, lines, given = _argument_sources(r.get("value_from"), pos)
                # What the call is made on is an input too where the callee
                # reads its own object: a method taking nothing else, or one
                # called on its own object by the function traced.
                receiver = (pos is None and not given) or (
                    pos is not None and RECEIVER in pos
                )
                given = given or receiver
                if r.get("top_level"):
                    if r.get("file_serves"):
                        enter(ORIGIN_SERVES, r["file_serves"])
                    else:
                        enter(ORIGIN_UNCALLED)
                    continue
                visited.add(r["id"])
                params, held, built = _read_arguments(
                    r, pos, params, lines, given, answering, receiver
                )
                serves = list(facts.get("serves") or ()) + list(
                    facts.get("guards") or ()
                )
                if serves or not facts.get("called"):
                    if built and (not given or _takes_parameters(r.get("signature"))):
                        # Where outside input comes in through parameters,
                        # values built from none of them are the code's own.
                        settled.append(
                            {**place, "proven": _BUILT.format(via=r.get("via"))}
                        )
                    elif serves:
                        enter(ORIGIN_SERVES, serves, takes=params, at=lines)
                    else:
                        enter(ORIGIN_UNCALLED)
                elif params:
                    if level >= depth:
                        enter(ORIGIN_DEEP)
                    else:
                        nxt.append((r["id"], params, here, passed))
                elif given and r.get("outer") and not built:
                    # A function declared inside another may hand on what
                    # that one was given: where its values start is where
                    # the outer function's do.
                    if level >= depth:
                        enter(ORIGIN_DEEP)
                    else:
                        nxt.append(
                            (r["outer"], None, [r.get("outer_name"), *here], passed)
                        )
                        outers[r["outer"]] = {
                            "id": r["outer"],
                            "file": r["file"],
                            "name": r.get("outer_name"),
                            "kind": None,
                            "line": r.get("line"),
                            "via": r.get("name"),
                        }
                elif built:
                    settled.append({**place, "proven": _BUILT.format(via=r.get("via"))})
                else:
                    # A value from the code's own object: where it starts
                    # is not followed.
                    enter(ORIGIN_HELD)
                if serves and params and facts.get("called") and level < depth:
                    # A handler other code calls too: its callers' values
                    # reach the check as well.
                    nxt.append((r["id"], params, here, passed))
        frontier = nxt
    out = sorted(
        entries.values(),
        key=lambda e: (
            bool(e["guarded"]),
            _ORIGIN_ORDER.get(e["origin"], 9),
            len(e["path"]),
            e["file"] or "",
            e.get("line") or 0,
        ),
    )
    entered = {e["id"] for e in out}
    kept, once = [], set()
    for row in settled:
        if row["id"] in entered or (row["id"], row.get("line")) in once:
            continue
        once.add((row["id"], row.get("line")))
        kept.append(row)
    return {"entries": out, "settled": kept, "callers": visited}


_ORIGIN_ORDER = {
    ORIGIN_SERVES: 0,
    ORIGIN_HANDED: 1,
    ORIGIN_UNCALLED: 2,
    ORIGIN_HELD: 3,
    ORIGIN_DEEP: 4,
}


def origin_words(entry, check):
    """``outside input reaches Check from POST /x: handler -> svc -> Check``."""
    where = {
        ORIGIN_SERVES: f"from {', '.join(entry['serves'][:3])}"
        + (f" and {len(entry['serves']) - 3} more" if len(entry["serves"]) > 3 else ""),
        ORIGIN_UNCALLED: "from code nothing in the graph calls (a start, a script, a callback or an export)",
        ORIGIN_HANDED: "from whatever runs this code, which is handed on as a value",
        ORIGIN_HELD: "from what this code's object holds or a parameter it takes apart",
        ORIGIN_DEEP: f"from further up than {ORIGIN_DEPTH} calls",
    }[entry["origin"]]
    path = " -> ".join([*entry["path"], check][:8])
    said = f"outside input reaches {check} {where}: {path}"
    if entry.get("guarded"):
        said += f"; it passes the check the plan changes in {entry['guarded']} first"
    return said
