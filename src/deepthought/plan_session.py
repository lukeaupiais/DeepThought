"""A plan built one edit at a time, with an answer to each edit at once.

``open_plan`` starts a session pinned to one complete snapshot. Each
``add_edit`` resolves that one edit, reads its direct dependents (the places
that must change with a breaking edit, the places to re-test after a
behaviour change) and the calls naming it that no rule could link, and
caches them. The answer is the delta against the plan as it stood: the
edit as resolved, coverage of all forced places, the forced places this
edit adds that no edit covers (and the first one to fix), the places it
now covers for earlier edits, what to re-test, what the graph could not see,
and the next step. ``drop_edit`` answers the same way, with the places that
reopen. Coverage is recomputed from the cache, so an edit costs one bounded
read of the graph and no walk; ``check_plan`` gives the whole plan's
transitive re-test scope.

Sessions live in the process that serves the graph (the MCP server), at
most ``MAX_SESSIONS`` at once; the oldest is dropped first.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import re
import weakref
from uuid import uuid4

from .query import answer_format as fmt
from .common import call_budget
from . import plan_shape as shape
from .query.blast_radius import (
    _CONTRACT_KINDS,
    _NODE,
    _components,
    _is_test,
    _rows,
    _seeds,
    blast_radius,
    check_exits,
    passed_on_callers,
)
from .analysis.engine.edge_coverage import EXTERNAL_REASONS
from .plan_check import (
    _DEPENDENT,
    _DIRECT,
    _USES,
    injected_replacement,
    BREAKING,
    _is_place,
    copied_target,
    _order,
    _short,
    _sites,
    check_plan,
    edit_seeds,
    split_by_parts,
    UnknownParts,
    parse_plan,
)

MAX_SESSIONS = 32
# Edits read at once when a plan opens with them.
_READS = 8
# A plan grows step by step as its impact is worked through; a large
# migration can hold thousands of steps (one per declaration it changes).
MAX_EDITS = 5000

_AMBIGUOUS = (
    "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE u.candidates IS NOT NULL "
    "AND any(c IN u.candidates WHERE c IN $qualified) "
    "RETURN count(u) AS n"
)
# The code a code generator writes for a service: the declarations in
# generated files whose names carry the service's name (its client and
# server types, their constructors and registration, whatever the
# generator calls them) and one method's stream types. Replacing or
# re-shaping the method regenerates them, so their users change.
_CODEGEN = (
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE f.generated_by IS NOT NULL "
    "MATCH (s:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "file_path: f.path}) WHERE NOT s:Field AND NOT s:Method "
    "AND (s.name CONTAINS $service OR s.name STARTS WITH $stream) "
    "RETURN elementId(s) AS id, s " + _NODE + " AS node"
)


# The other readers of a value an edited field holds a copy of: a field
# copied into it (``dto.Name = row.Name``: row.Name) and what reads that
# field, besides the code that makes the copy. They read the same datum,
# so they are offered as a hint, not as places the edit forces. A field
# copied into more than _KEY_COPIES fields is a key many records refer to
# (an id): its readers read the key, not the edited field's datum.
_KEY_COPIES = 3
# Edits that can change what a field's datum is (its type or meaning): a
# removed or renamed copy leaves its source's readers as they are.
_CHANGES_DATUM = ("change_signature", "change_behaviour")
# Readers of a copied-from value shown per component: a hint, kept short.
_COPY_READERS_SHOWN = 8
_COPY_READERS = (
    "UNWIND $ids AS id MATCH (t:Field) WHERE elementId(t) = id "
    "AND ($parts = [] OR last(split(t.name, '.')) IN $parts) "
    "MATCH (s:Field)-[:COPIES_FIELD]->(t) "
    "WHERE s.repo_url = $repo_url AND s.snapshot_id = $snapshot_id "
    "AND NOT elementId(s) IN $ids "
    "AND COUNT { (s)-[:COPIES_FIELD]->() } <= $key_copies "
    "MATCH (d)-[r:READS_FIELD]->(s) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT elementId(d) IN $ids AND NOT (d)-[:WRITES_FIELD]->(t) "
    "RETURN DISTINCT elementId(d) AS dependent, s.qualified_name AS changed, "
    "type(r) AS type, r.line AS line, r.evidence_type AS evidence, "
    "r.rule_id AS rule, null AS via, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: d:Contract, "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]} AS node, "
    "s.name AS source ORDER BY dependent, line"
)


# The fields a converter fills with copies: a function that reads a field
# and writes it into another (``dto.Name = row.Name``). Its change can
# change the copied datum, so the copied-from fields' other readers are
# offered as for an edited copy target.
_COPIES_MADE = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id AND NOT n:Field "
    "MATCH (n)-[:WRITES_FIELD]->(t:Field)<-[:COPIES_FIELD]-(s:Field) "
    "WHERE (n)-[:READS_FIELD]->(s) "
    "AND t.repo_url = $repo_url AND t.snapshot_id = $snapshot_id "
    "RETURN collect(DISTINCT elementId(t)) AS ids"
)


def _codegen_names(contract):
    """``Dispatcher/Listen`` -> the service name its generated code
    carries, and the method's stream prefix."""
    service, _, method = (contract.get("name") or "").rpartition("/")
    service = service.rsplit(".", 1)[-1]
    if not (service.isidentifier() and method.isidentifier()):
        return None
    return {"service": service, "stream": f"{service}_{method}"}


_GENERATED = (
    "UNWIND $files AS path "
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path}) "
    "WHERE f.generated_by IS NOT NULL RETURN collect(path) AS paths"
)
# Names an unknown target could have meant: declarations, contracts and
# packages whose name holds its last word, shortest first.
_CANDIDATES = (
    "MATCH (n {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE (n:Symbol OR n:Contract OR n:ExternalPackage) AND n.name IS NOT NULL "
    "AND all(w IN $words WHERE toLower(n.name) CONTAINS w) "
    "RETURN n.name AS name, coalesce(n.file_path, '') AS file, n.start_line AS line, "
    "[l IN labels(n) WHERE NOT l IN ['GraphNode', 'Symbol', 'Contract']][0] AS kind "
    "ORDER BY n:Contract DESC, coalesce(n.file_path, '') CONTAINS 'test' , "
    "size(n.name), n.name LIMIT 40"
)


# Other declarations or contracts named like an edit's target in any case: a
# table, the object stored in it and the class that holds its records often
# share a name, and an edit that picks the wrong one reaches little.
_ALIKE = (
    "MATCH (n {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE (n:Symbol OR n:Contract) AND n.name IS NOT NULL "
    "AND toLower(n.name) = toLower($name) AND n.qualified_name <> $qualified "
    "AND NOT n:DbColumn "
    "RETURN n.name AS name, coalesce(n.file_path, '') AS file, "
    "n.start_line AS line, "
    "[l IN labels(n) WHERE NOT l IN ['GraphNode', 'Symbol', 'Contract']][0] AS kind "
    "ORDER BY n:Contract DESC, file, line LIMIT 4"
)
# A declaration's own members (a class's methods and fields, an interface's
# methods, a module's declarations) or a file's declarations: removing,
# replacing or moving it takes them along, in any language, so the edit
# names them.
_MEMBERS = (
    "MATCH (t {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE (t:Symbol AND t.qualified_name = $qualified) "
    "OR (t:File AND t.path = $path) "
    "MATCH (t)-[:CONTAINS|DEFINES]->(m:Symbol) "
    "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    "RETURN m.name AS name, m.start_line AS line "
    "ORDER BY m.start_line, m.name"
)
_MOVES_MEMBERS = ("remove", "replace", "move")
_MEMBERS_SHOWN = 12
# Ops where picking the wrong one of several same-named targets matters.
_PICKS = ("remove", "move", "replace", "rename")


# Where a top-down plan starts: the contracts a title names (by protocol,
# service, or a long word in the contract's name) and the libraries whose
# names hold one of its words, with how much code uses each.
_START_CONTRACTS = (
    "MATCH (c:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WITH c, toLower(coalesce(c.protocol, '')) AS protocol, "
    "toLower(coalesce(c.service, '')) AS service, toLower(c.name) AS name "
    "WHERE NOT c:ErrorCode AND (any(w IN $words WHERE protocol = w "
    "OR (service <> '' AND service CONTAINS w)) "
    "OR any(w IN $rare WHERE name CONTAINS w)) "
    "RETURN [l IN labels(c) WHERE NOT l IN ['GraphNode', 'Contract']][0] AS kind, "
    "coalesce(c.service, c.table, c.name) AS owner, "
    "coalesce(c.file_path, '') AS file, count(c) AS n, min(c.name) AS first "
    "ORDER BY n DESC, owner LIMIT 30"
)
# A library matches when a title word starts one of its name's parts
# ("grpc" matches grpcio and @grpc/grpc-js, "mirror" doesn't match
# prosemirror-view): the parts a package manager's names are made of.
_NAME_PARTS = (
    "split(reduce(s = toLower(p.name), c IN ['@', '/', '.', '_', ':'] | "
    "replace(s, c, '-')), '-')"
)
# How many contracts' names hold each title word: only a rare word names
# the contracts a change is about (a table's own name, not a word most
# contract names share).
_WORD_COUNTS = (
    "UNWIND $words AS w "
    "OPTIONAL MATCH (c:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE NOT c:ErrorCode AND toLower(c.name) CONTAINS w "
    "WITH w, count(c) AS n "
    "OPTIONAL MATCH (p:ExternalPackage {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE any(t IN " + _NAME_PARTS + " WHERE t STARTS WITH w) "
    "RETURN w, n, count(p) AS packages"
)
_RARE = 25
_RARE_PACKAGES = 12
_START_PACKAGES = (
    "MATCH (p:ExternalPackage {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WITH p, " + _NAME_PARTS + " AS parts "
    "WHERE any(w IN $package_words WHERE any(t IN parts WHERE t STARTS WITH w)) "
    "MATCH (u)-[:USES_PACKAGE]->(p) "
    "RETURN p.name AS name, count(DISTINCT u) AS users "
    "ORDER BY users DESC, name LIMIT 8"
)
_KIND_WORDS = {
    "GrpcMethod": "gRPC method",
    "HttpRoute": "HTTP route",
    "DbTable": "table",
    "DbColumn": "column",
}


_PLAIN_WORDS = frozenset(
    "the and for from into onto with without out all any each every this that "
    "move migrate change replace rename remove drop add use new old plan code "
    "stop start then off over".split()
)


def _title_words(title):
    """The words of a plan title worth matching: three letters or more, not
    the plain words any plan title has."""
    return sorted(
        {
            w
            for w in re.findall(r"[a-z0-9]+", (title or "").lower())
            if len(w) >= 3 and w not in _PLAIN_WORDS
        }
    )


async def _start(service, repo_url, snapshot_id, title, timeout):
    """The contracts and libraries a new plan's title names, as the places
    to start a top-down plan; None when the title names none."""
    # The repository's own name matches its own packages, not a change.
    words = [w for w in _title_words(title) if w not in repo_url.lower()]
    if not words:
        return None
    params = {"repo_url": repo_url, "snapshot_id": snapshot_id, "words": words}
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            counts = await (await tx.run(_WORD_COUNTS, params)).data()
            params["rare"] = [
                r["w"] for r in counts if len(r["w"]) >= 6 and 0 < r["n"] <= _RARE
            ]
            params["package_words"] = [
                r["w"]
                for r in counts
                if len(r["w"]) >= 4 and 0 < r["packages"] <= _RARE_PACKAGES
            ]
            contracts = await (await tx.run(_START_CONTRACTS, params)).data()
            packages = await (await tx.run(_START_PACKAGES, params)).data()
        finally:
            await tx.rollback()
    answer = _start_answer(contracts, packages)
    if answer:
        answer["_items"] = [
            {
                "owner": r["owner"],
                "says": f"{r['n']} {_KIND_WORDS.get(r['kind'], 'contract')}(s) of "
                f"{r['owner']}",
            }
            for r in contracts
        ] + [
            {
                "package": p["name"],
                "says": f"library {p['name']} (used by {p['users']})",
            }
            for p in packages
        ]
    return answer


def _start_answer(contracts, packages):
    if not contracts and not packages:
        return None
    lines = []
    for row in contracts:
        kind = _KIND_WORDS.get(row["kind"], (row["kind"] or "contract").lower())
        where = f"{row['file']} " if row["file"] else ""
        lines.append(
            f"{where}{row['owner']}: {row['n']} {kind}{'s' if row['n'] != 1 else ''}"
            f", e.g. {row['first']}"
        )
    libs = [f"{p['name']}: used by {p['users']}" for p in packages]
    parts = []
    if contracts:
        parts.append(f"{len(contracts)} contract group(s)")
    if packages:
        parts.append(f"{len(packages)} librar{'y' if len(packages) == 1 else 'ies'}")
    out = {
        "says": "The title names " + " and ".join(parts) + ": a top-down plan "
        "starts there, one edit for each, and each edit lists what it forces.",
    }
    if lines:
        out["contracts"] = lines
    if libs:
        out["libraries"] = libs
    first = contracts[0]["first"] if contracts else packages[0]["name"]
    out["next"] = (
        f'addPlanEdit(op="replace", target="{first}", replacement="..."), then '
        "the same for each group and library listed that the change moves."
    )
    return out


def _scope(repo_url, snapshot_id):
    return {"repo_url": repo_url, "snapshot_id": snapshot_id}


# Declaration kinds no call names: unlinked calls of their names are
# someone else's.
_NOT_CALLED = frozenset(
    {"field", "property", "typealias", "interface", "enum", "namespace", "variable"}
)
_UNRESOLVED = (
    "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE u.candidates IS NULL AND u.name IS NOT NULL "
    "AND NOT coalesce(u.reason, '') IN $external "
    "WITH u, last(split(u.name, '.')) AS last WHERE last IN $names "
    "RETURN last AS name, count(u) AS n ORDER BY n DESC, name"
)


# The code that copies a record member by member (``member_copies``, see
# ``syntax._member_copies``): its reads of the record's members on the
# lines of one record literal. A member added to the record is dropped
# there until the copy names it too, so an add to a record forces it.
_MEMBER_COPIERS = (
    "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id "
    "MATCH (d)-[r:READS_FIELD]->(f) "
    "WHERE d.member_copies IS NOT NULL AND d.repo_url = $repo_url "
    "AND d.snapshot_id = $snapshot_id AND NOT elementId(d) IN $ids "
    "RETURN elementId(f) AS target, f.qualified_name AS changed, "
    "elementId(d) AS dependent, 'COPIES_MEMBERS' AS type, r.line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, null AS via, "
    "d.member_copies AS copies, last(split(f.name, '.')) AS member, "
    + _DEPENDENT
    + " AS node ORDER BY dependent, line"
)


def member_copiers(rows):
    """The ``_MEMBER_COPIERS`` rows of the dependents whose reads of the
    record's members fall in one record literal that copies two or more of
    them under their own names; one row per dependent."""
    by = OrderedDict()
    for row in rows:
        by.setdefault(row["dependent"], []).append(row)
    kept = []
    for reads in by.values():
        for copy in reads[0].get("copies") or ():
            span, _, names = copy.partition(":")
            first, _, last = span.partition("-")
            try:
                first, last = int(first), int(last)
            except ValueError:
                continue
            named = {n.lower() for n in names.split(",")}
            inside = [
                r
                for r in reads
                if r["line"] is not None
                and first <= r["line"] <= last
                and (r["member"] or "").lower() in named
            ]
            if len({r["member"] for r in inside}) >= 2:
                kept.append({**inside[0], "line": first, "names": sorted(named)})
                break
    return kept


# The records a member-by-member copy builds: a type its copier takes,
# returns, names or constructs, other than the record it reads, holding two or more members under
# the names the copy gives. A member added to the record it reads reaches
# that one too (a copy of a filter into a saved filter carries the new
# member only when the saved filter holds it), so its own copiers are forced
# as well. Read from SIGNATURE_USES, USES_TYPE, CALLS (a class constructed)
# and CONTAINS, the same in every focus language.
_COPY_TARGETS = (
    "UNWIND $deps AS dep MATCH (d) WHERE elementId(d) = dep "
    "MATCH (d)-[:SIGNATURE_USES|USES_TYPE|CALLS]->(t:Symbol) "
    "WHERE t.kind IN $type_kinds AND NOT elementId(t) IN $done "
    "AND NOT EXISTS { MATCH (t)-[:CONTAINS]->(s) WHERE elementId(s) IN $sources } "
    "MATCH (t)-[:CONTAINS]->(m:Symbol) "
    "WHERE toLower(last(split(m.name, '.'))) IN $names "
    "WITH t, collect(DISTINCT elementId(m)) AS members "
    "WHERE size(members) >= 2 "
    "RETURN elementId(t) AS type, members"
)

# The other side of the contracts the code a step forces to change serves:
# a route's or RPC's clients, a destination's consumers. They observe the
# forced change as they would a step's own (``plan_check._DIRECT``), so
# they are re-tested. Read from HANDLES/PUBLISHES and REQUESTS/CONSUMES, the
# same for every contract kind and focus language.
_OBSERVERS = (
    "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (t)-[:HANDLES|PUBLISHES]->(c:Contract)<-[r:REQUESTS|CONSUMES]-(d) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, t.qualified_name AS changed, "
    "elementId(d) AS dependent, type(r) AS type, r.line AS line, "
    "r.evidence_type AS evidence, r.rule_id AS rule, c.name AS via, "
    + _DEPENDENT
    + " AS node ORDER BY dependent, line"
)

# How many records deep a member added to a record is followed through the
# copies built from it.
_COPY_DEPTH = 3


async def member_copier_rows(tx, seeds, repo_url, snapshot_id):
    """The member-by-member copiers of the record whose members are
    ``seeds``, and of each record those copies build (``_COPY_TARGETS``),
    up to ``_COPY_DEPTH`` records deep."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}
    ids = sorted(seeds)
    found, seen, done = [], set(seeds), set()
    for _ in range(_COPY_DEPTH):
        rows = [
            r
            for r in member_copiers(
                await _rows(
                    tx,
                    _MEMBER_COPIERS,
                    ids=ids,
                    contract_kinds=_CONTRACT_KINDS,
                    **scope,
                )
            )
            if r["dependent"] not in seen
        ]
        if not rows:
            break
        found.extend(rows)
        seen.update(r["dependent"] for r in rows)
        targets = await _rows(
            tx,
            _COPY_TARGETS,
            deps=sorted({r["dependent"] for r in rows}),
            names=sorted({n for r in rows for n in r["names"]}),
            sources=sorted(set(ids)),
            done=sorted(done),
            type_kinds=shape.TYPE_KINDS,
            **scope,
        )
        done.update(t["type"] for t in targets)
        ids = sorted({m for t in targets for m in t["members"]})
        if not ids:
            break
    return found


def _sessions(service):
    store = getattr(service, "_plan_sessions", None)
    if store is None:
        store = service._plan_sessions = OrderedDict()
    return store


def _session(service, session_id):
    store = _sessions(service)
    if not isinstance(session_id, str) or session_id not in store:
        raise ValueError(f"no open plan session {session_id!r}; open one with openPlan")
    store.move_to_end(session_id)
    return store[session_id]


LAYERS = ("services_and_contracts", "components", "edits")


def _layer(root):
    if root.get("contract"):
        return "services_and_contracts"
    if root.get("file_node"):
        return "components"
    return "edits"


# How many layers of generated code a change passes through (generated code
# that uses other generated code: a query that returns a generated model).
_GENERATED_DEPTH = 3


async def _generated_dependents(tx, rows, walked, repo_url, snapshot_id):
    """{id: node} of the declarations in generated files among ``rows``'
    dependents that are not walked yet."""
    candidates = {
        r["dependent"]: r["node"]
        for r in rows
        if r["dependent"] not in walked
        and r["node"].get("file")
        and not r["node"].get("file_node")
        and not r["node"].get("contract")
    }
    if not candidates:
        return {}
    made = await _rows(
        tx,
        _GENERATED,
        files=sorted({n["file"] for n in candidates.values()}),
        **_scope(repo_url, snapshot_id),
    )
    paths = set(made[0]["paths"]) if made else set()
    return {i: n for i, n in candidates.items() if n["file"] in paths}


# Edits that change a file's code without taking the file away: the
# declarations that change are the ones the edit names (``parts``); the
# rest of the file is reached only through its links. Removing, moving or
# replacing a file takes everything in it.
_NAMED_OPS = ("change_signature", "change_behaviour", "deprecate", "rename")

# The declarations of a file the edit names, what they contain, and the
# contracts (RPCs, routes, messages) declared inside them.
_FILE_PARTS = (
    "MATCH (f:File) WHERE elementId(f) = $file "
    "CALL { WITH f "
    "MATCH (f)-[:DECLARES|CONTAINS|DEFINES]->(d) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "AND NOT d:Component AND d.source_definition_id IS NULL "
    "AND last(split(coalesce(d.name, d.qualified_name), '.')) IN $parts "
    "OPTIONAL MATCH (d)-[:CONTAINS|DEFINES|HAS_FIELD|HAS_COLUMN*1..10]->(m) "
    "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    "AND m.source_definition_id IS NULL "
    "WITH f, d, collect(DISTINCT m) AS inside "
    "OPTIONAL MATCH (c:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE c.declared_in IS NOT NULL AND d.start_line IS NOT NULL "
    "AND any(at IN CASE WHEN c.declared_in IS :: STRING "
    "THEN [c.declared_in] ELSE c.declared_in END "
    "WHERE at STARTS WITH f.path + ':' "
    "AND toInteger(last(split(at, ':'))) >= d.start_line "
    "AND toInteger(last(split(at, ':'))) <= coalesce(d.end_line, d.start_line)) "
    "WITH d, inside, collect(DISTINCT c) AS declared "
    "UNWIND [d] + inside + declared AS s "
    "RETURN s, s = d AS named "
    # A contract the file declares (an RPC, a route, an operation) is a part
    # too, named as its name or a path segment of it: a service's name
    # names its RPCs.
    "UNION WITH f "
    "MATCH (s:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE s.declared_in IS NOT NULL "
    "AND any(at IN CASE WHEN s.declared_in IS :: STRING "
    "THEN [s.declared_in] ELSE s.declared_in END WHERE at STARTS WITH f.path + ':') "
    "AND any(p IN $parts WHERE s.name = p "
    "OR any(seg IN split(replace(s.name, '.', '/'), '/') WHERE seg = p)) "
    "RETURN s, true AS named } "
    "RETURN elementId(s) AS id, s " + _NODE + " AS node, named"
)

# Of the declarations a step holds, the ones that use what it names, along
# the links impact follows (calls, type uses, reads, implementations...).
_LINKED = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH (s)-[:" + _USES + "*1..3]->(t) WHERE elementId(t) IN $named "
    "RETURN DISTINCT id"
)


def _part(node):
    return (node.get("name") or node.get("qualified_name") or "").rsplit(".", 1)[-1]


def _segments(node):
    """The names a part answers to: its own name's last part, and for a
    contract each path segment of its name."""
    name = node.get("name") or node.get("qualified_name") or ""
    out = {_part(node), name}
    if node.get("contract"):
        out |= set(name.replace(".", "/").split("/"))
    return out - {""}


def _no_such_parts(root, parts, found, there):
    """Raise when ``parts`` names a declaration the target does not hold."""
    missing = sorted(set(parts) - {seg for n in found for seg in _segments(n)})
    if missing:
        listed = ", ".join(sorted({_part(n) for n in there} - {""})[:30]) or "none"
        raise UnknownParts(
            f"{root.get('name')} has no part named {', '.join(missing)}; "
            f"its parts: {listed}"
        )


def _root_id(root, seeds):
    """The element id of an edit's target among its seeds."""
    for ident, node in seeds.items():
        if node is root:
            return ident
    for ident, node in seeds.items():
        if node.get("qualified_name") == root.get("qualified_name") and (
            node.get("file") == root.get("file")
        ):
            return ident
    return None


async def _file_declarations(tx, file_id, repo_url, snapshot_id):
    """The declarations a file declares and the contracts declared in it."""
    return await _rows(
        tx,
        "MATCH (f:File) WHERE elementId(f) = $file "
        "CALL { WITH f MATCH (f)-[:DECLARES|CONTAINS|DEFINES]->(d) "
        "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
        "AND NOT d:Component RETURN d AS s "
        "UNION WITH f MATCH (s:Contract {repo_url: $repo_url, "
        "snapshot_id: $snapshot_id}) WHERE s.declared_in IS NOT NULL "
        "AND any(at IN CASE WHEN s.declared_in IS :: STRING "
        "THEN [s.declared_in] ELSE s.declared_in END "
        "WHERE at STARTS WITH f.path + ':') RETURN s } "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node",
        file=file_id,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        contract_kinds=_CONTRACT_KINDS,
    )


async def _named_seeds(tx, root, seeds, edit, repo_url, snapshot_id):
    """(seeds, named): an edit on a file that changes its code reaches from
    the declarations it names (``parts``), not from every declaration in
    the file. With no parts it names none: only what links to the file
    itself is reached, and the step is asked to name what changes.
    ``named`` is None when the edit takes its whole target."""
    if edit["op"] not in _NAMED_OPS:
        return seeds, None
    parts = [p.rsplit(".", 1)[-1] for p in edit.get("parts") or ()]
    if not root.get("file_node"):
        if not parts:
            return seeds, {_root_id(root, seeds)} - {None}
        named = {
            ident
            for ident, node in seeds.items()
            if node is not root and (node.get("name") or "").rsplit(".", 1)[-1] in parts
        }
        _no_such_parts(root, parts, [seeds[i] for i in named], list(seeds.values()))
        if edit["op"] in BREAKING:
            # Users of the other parts are split off by ``split_by_parts``.
            return seeds, named
        # A behaviour change in some parts reaches from those parts and
        # what they contain, not from the rest of the declaration.
        inside = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
            "MATCH (d)-[:CONTAINS|DEFINES|HAS_FIELD|HAS_COLUMN*1..10]->(m) "
            "WHERE elementId(m) IN $seeds RETURN DISTINCT elementId(m) AS id",
            ids=sorted(named),
            seeds=sorted(seeds),
        )
        keep = named | {row["id"] for row in inside}
        return {i: n for i, n in seeds.items() if i in keep}, named
    kept = {ident: node for ident, node in seeds.items() if node.get("file_node")}
    if not parts:
        # A change to a file's code is a change to some of its declarations:
        # the step names them, so the plan (and an answer read from it)
        # says which declarations change, not just which file.
        there = await _file_declarations(
            tx, _root_id(root, seeds), repo_url, snapshot_id
        )
        names = sorted({_part(row["node"]) for row in there} - {""})
        raise UnknownParts(
            f"{root.get('name')} is a file: name the declarations whose code "
            "changes, parts=[...] (or the RPCs or routes it declares), or "
            "target them (targets=[...]). It declares: "
            + (", ".join(names) or "nothing the graph holds")
        )
    rows = await _rows(
        tx,
        _FILE_PARTS,
        file=_root_id(root, seeds),
        parts=parts,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        contract_kinds=_CONTRACT_KINDS,
    )
    named = {row["id"] for row in rows if row["named"]}
    matched = {
        p for p in parts for row in rows if row["named"] and p in _segments(row["node"])
    }
    if matched < set(parts):
        there = await _file_declarations(
            tx, _root_id(root, seeds), repo_url, snapshot_id
        )
        _no_such_parts(
            root,
            parts,
            [row["node"] for row in rows if row["named"]],
            [row["node"] for row in there],
        )
    for row in rows:
        kept.setdefault(row["id"], row["node"])
    return kept, named


async def _held(tx, root, seeds, named, repo_url, snapshot_id):
    """The declarations a step holds that its change reaches: all of them
    when the step takes its whole target; else the ones it names and the
    ones that use those, by a link the graph holds."""
    held = {
        ident: node
        for ident, node in seeds.items()
        if node.get("file") and not node.get("contract") and not node.get("file_node")
    }
    if named is None:
        return held
    rest = sorted(set(held) - named)
    linked = set()
    if rest and named:
        linked = {
            row["id"]
            for row in await _rows(
                tx,
                _LINKED,
                ids=rest,
                named=sorted(named),
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
        }
    return {i: n for i, n in held.items() if i in named or i in linked}


class SlowStep(Exception):
    """A step whose reach the database could not read in time, even given
    the longer limit of a second try."""


# The limit a step's reach is read again under after the session's own
# limit ran out: a large repository's wide steps take longer than one
# lookup, and the first reads after a start run on a cold page cache.
_SLOW_STEP_TIMEOUT = 300


def _timed_out(error):
    return "TransactionTimedOut" in str(getattr(error, "code", "") or "")


async def _read_step(service, edit, repo_url, snapshot_id, timeout):
    """``_read_edit``, read a second time under a longer limit when the
    database timed the first read out; ``SlowStep`` when that runs out
    too, so the step is refused on its own and the call's other steps
    stay."""
    try:
        return await _read_edit(
            service, edit, repo_url, snapshot_id, call_budget.limit(timeout)
        )
    except Exception as error:
        if not _timed_out(error):
            raise
    try:
        longer = call_budget.limit(max(timeout or 0, _SLOW_STEP_TIMEOUT))
        return await _read_edit(service, edit, repo_url, snapshot_id, longer)
    except Exception as error:
        if not _timed_out(error):
            raise
        raise SlowStep(
            "what this step reaches could not be read in the time a call has; "
            "split it into smaller steps (fewer parts, or a part instead of "
            "the whole file) or name a narrower target"
        ) from error


# The records a file defines: declarations holding members (fields or
# properties) and no code of their own.
_FILE_RECORDS = (
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: $path})"
    "-[:DEFINES|DECLARES|CONTAINS]->(s) "
    "WHERE s.repo_url = $repo_url AND s.snapshot_id = $snapshot_id "
    "AND s.qualified_name IS NOT NULL "
    "AND EXISTS { (s)-[:CONTAINS]->(:Field) } "
    "RETURN DISTINCT s.name AS name, s.qualified_name AS qualified "
    "ORDER BY qualified"
)


async def _member_owner(tx, root, edit, repo_url, snapshot_id):
    """The qualified name of the record an ``add`` step targeting a whole
    file adds its member to: the record its name is written under
    (``Owner.member``), else the file's only record. ``None`` when the file
    holds no such record or the step does not say which."""
    rows = await _rows(
        tx, _FILE_RECORDS, path=root.get("file"), **_scope(repo_url, snapshot_id)
    )
    if not rows:
        return None
    name = str(edit.get("name") or "")
    owner = name.rsplit(".", 1)[0] if "." in name else ""
    named = [r for r in rows if owner and r["name"] == owner.rsplit(".", 1)[-1]]
    if len(named) == 1:
        return named[0]["qualified"]
    if not owner and len(rows) == 1:
        return rows[0]["qualified"]
    return None


async def _read_edit(service, edit, repo_url, snapshot_id, timeout):
    """Resolve one edit and read what it forces and what hides from it."""
    target = copied_target(edit["target"])
    # An add at a place inside an existing declaration adds code to it: the
    # declaration's behaviour changes, so it is walked as a behaviour change.
    inside = edit["op"] == "add" and _is_place(target)
    op = "change_behaviour" if inside else edit["op"]
    if _is_place(target):
        target = await service._anchor(target, repo_url, snapshot_id, 5)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            root, seeds = await edit_seeds(tx, target, op, repo_url, snapshot_id)
            if op == "add" and root.get("file_node"):
                # A member added "in a file" is a member added to the record
                # of that file it belongs to: the same intent, however the
                # target is written, reaches the same code.
                owner = await _member_owner(tx, root, edit, repo_url, snapshot_id)
                if owner:
                    root, seeds = await edit_seeds(tx, owner, op, repo_url, snapshot_id)
            seeds, names_changed = await _named_seeds(
                tx, root, seeds, edit, repo_url, snapshot_id
            )
            held = await _held(tx, root, seeds, names_changed, repo_url, snapshot_id)
            replacement = None
            if edit.get("replacement"):
                # What replaces the target: in the snapshot already, or new.
                try:
                    replacement = _short(
                        (await _seeds(tx, edit["replacement"], repo_url, snapshot_id))[
                            0
                        ]
                    )
                except ValueError:
                    replacement = {"name": edit["replacement"], "status": "new"}
            injecting = await injected_replacement(tx, edit, repo_url, snapshot_id)
            rows = []
            if op != "add":
                rows = await _rows(
                    tx,
                    _DIRECT,
                    ids=sorted(seeds),
                    **injecting,
                    removes=edit["op"] == "remove",
                    observes=op == "change_behaviour",
                    moves=edit["op"] in ("remove", "move", "replace"),
                    retypes=edit["op"] == "change_signature",
                    overrides=edit["op"] in ("change_signature", "rename"),
                    parts=[p.rsplit(".", 1)[-1] for p in edit.get("parts") or ()],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
            codegen = (
                _codegen_names(root)
                if edit["op"] in BREAKING and root.get("contract_kind") == "GrpcMethod"
                else None
            )
            if codegen:
                made = await _rows(
                    tx,
                    _CODEGEN,
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                    **codegen,
                )
                if made:
                    seeds = {**seeds, **{row["id"]: row["node"] for row in made}}
                    rows = await _rows(
                        tx,
                        _DIRECT,
                        ids=sorted(seeds),
                        **injecting,
                        removes=edit["op"] == "remove",
                        observes=op == "change_behaviour",
                        moves=edit["op"] in ("remove", "move", "replace"),
                        retypes=edit["op"] == "change_signature",
                        overrides=edit["op"] in ("change_signature", "rename"),
                        parts=[p.rsplit(".", 1)[-1] for p in edit.get("parts") or ()],
                        repo_url=repo_url,
                        snapshot_id=snapshot_id,
                        contract_kinds=_CONTRACT_KINDS,
                    )
            # Generated code passes a change on: regenerating it changes its
            # declarations (a query's result struct, a message's field), so
            # their hand-written users change too. Its places stay listed,
            # to regenerate; what uses them is walked as the target's.
            walked, kept = dict(seeds), []
            for _ in range(_GENERATED_DEPTH):
                passing = await _generated_dependents(
                    tx, rows, walked, repo_url, snapshot_id
                )
                if not passing:
                    break
                walked.update(passing)
                kept += [r for r in rows if r["dependent"] in passing]
                rows = kept + await _rows(
                    tx,
                    _DIRECT,
                    ids=sorted(walked),
                    **injecting,
                    removes=edit["op"] == "remove",
                    observes=op == "change_behaviour",
                    moves=edit["op"] in ("remove", "move", "replace"),
                    retypes=edit["op"] == "change_signature",
                    overrides=edit["op"] in ("change_signature", "rename"),
                    parts=[],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
            declared = [
                n
                for n in seeds.values()
                if not n.get("contract") and not n.get("file_node")
            ]
            # Only a callable is called by its name: a field, type or enum
            # is not, and a TypeScript constructor runs through its class.
            names = sorted(
                {
                    (n.get("name") or "").split(".")[-1]
                    for n in declared
                    if (n.get("kind") or "").lower() not in _NOT_CALLED
                }
                - {"", "constructor"}
            )
            ambiguous = await _rows(
                tx,
                _AMBIGUOUS,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                qualified=sorted({n["qualified_name"] for n in declared}),
            )
            unresolved = await _rows(
                tx,
                _UNRESOLVED,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                names=names,
                external=sorted(EXTERNAL_REASONS),
            )
            files = sorted({r["node"]["file"] for r in rows if r["node"].get("file")})
            component = await _components(tx, files, repo_url, snapshot_id)
            generated = await _rows(
                tx, _GENERATED, files=files, **_scope(repo_url, snapshot_id)
            )
            alike = []
            if edit["op"] in _PICKS and root.get("name"):
                alike = await _rows(
                    tx,
                    _ALIKE,
                    name=root["name"],
                    qualified=root.get("qualified_name") or "",
                    **_scope(repo_url, snapshot_id),
                )
            members = []
            if edit["op"] in _MOVES_MEMBERS and (
                root.get("qualified_name") or root.get("file_node")
            ):
                members = await _rows(
                    tx,
                    _MEMBERS,
                    qualified=root.get("qualified_name") or "",
                    path=root.get("file") if root.get("file_node") else "",
                    **_scope(repo_url, snapshot_id),
                )
            found = _sites(rows, edit["id"])
            copiers = {}
            if (
                edit["op"] == "add"
                and not root.get("file_node")
                and not root.get("contract")
            ):
                # A member added to a record: the code copying the record
                # member by member must name it too.
                copiers = _sites(
                    await member_copier_rows(tx, seeds, repo_url, snapshot_id),
                    edit["id"],
                )
            retest_parts = {}
            # A file's named parts already narrowed its seeds: every user
            # found uses one of them.
            if (
                edit.get("parts")
                and edit["op"] in BREAKING
                and not root.get("file_node")
            ):
                found, retest_parts = await split_by_parts(
                    tx,
                    root,
                    seeds,
                    found,
                    edit["parts"],
                    repo_url,
                    snapshot_id,
                )
            # Code a step forces to change is changed code too: where it
            # serves a contract, the other side observes the change.
            forced_now = found if edit["op"] in BREAKING else copiers
            observed = {
                k: v
                for k, v in _sites(
                    await _rows(
                        tx,
                        _OBSERVERS,
                        ids=sorted(set(forced_now) - set(seeds)),
                        contract_kinds=_CONTRACT_KINDS,
                        **_scope(repo_url, snapshot_id),
                    ),
                    edit["id"],
                ).items()
                if k not in found and k not in seeds and k not in copiers
            }
            copies = []
            if edit["op"] in _CHANGES_DATUM:
                made = await _rows(
                    tx,
                    _COPIES_MADE,
                    ids=sorted(seeds),
                    **_scope(repo_url, snapshot_id),
                )
                copies = await _rows(
                    tx,
                    _COPY_READERS,
                    ids=sorted(set(seeds) | set(made[0]["ids"] if made else ())),
                    key_copies=_KEY_COPIES,
                    parts=[p.rsplit(".", 1)[-1] for p in edit.get("parts") or ()],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                    contract_kinds=_CONTRACT_KINDS,
                )
            copy_readers = {
                k: v for k, v in _sites(copies, edit["id"]).items() if k not in found
            }
            if copy_readers:
                copy_files = sorted(
                    {s["file"] for s in copy_readers.values()} - set(files)
                )
                component.update(
                    await _components(tx, copy_files, repo_url, snapshot_id)
                )
        finally:
            await tx.rollback()
    checks = []
    exits = await _check_exits(
        service, edit, root, seeds, repo_url, snapshot_id, timeout, checks
    )
    deeper = None
    if checks and edit["op"] not in BREAKING:
        deeper = await _deeper_reach(
            service, edit, seeds, set(checks), found, repo_url, snapshot_id, timeout
        )
    made = set(generated[0]["paths"]) if generated else set()
    named = {n.get("qualified_name"): n.get("name") for n in seeds.values()}
    sources = {r["changed"]: r["source"] for r in copies}
    for site in found.values():
        site["changed"] = {named.get(q) or q for q in site["depends_on"]}
        site["component"] = component.get(site["file"])
        site["generated"] = site["file"] in made
    for site in copy_readers.values():
        site["changed"] = {sources.get(q) or q for q in site["depends_on"]}
        site["component"] = component.get(site["file"])
    return {
        "edit": edit,
        "target": target,
        "root": root,
        "seeds": set(seeds),
        # A step on a file's code that names none of its declarations.
        "names_nothing": bool(root.get("file_node")) and names_changed == set(),
        # The declarations the target holds (a file's, a class's members):
        # the step's own code, each a place of the plan.
        "held": {
            ident: {
                "file": node["file"],
                "line": node.get("start_line"),
                "name": node.get("name") or fmt.short_name(node.get("qualified_name")),
            }
            for ident, node in held.items()
        },
        # Users that must change with a breaking edit; users to re-test
        # after a behaviour change.
        "forced": found if edit["op"] in BREAKING else copiers,
        "retest": (
            dict(observed)
            if edit["op"] in BREAKING
            else {k: v for k, v in found.items() if k not in copiers} | observed
        ),
        # The existing declaration an add at a place puts its code in.
        "inside": _short(root) if inside else None,
        # Users of the parts of the target that stay: re-tested, not forced.
        "retest_parts": retest_parts,
        # Readers of a value the target holds a copy of (a hint).
        "copy_readers": copy_readers,
        # Callers past the direct ones that a changed check's decision
        # reaches through what they hand it (``_deeper_reach``).
        "deeper": deeper,
        # Where the data the target checks leaves the code without it.
        "exits": exits,
        "replacement": replacement,
        "alike": [dict(r) for r in alike],
        "members": [(r["name"] or "").rsplit(".", 1)[-1] for r in members if r["name"]],
        "unseen": {
            "ambiguous_calls_naming_it": ambiguous[0]["n"] if ambiguous else 0,
            "unlinked_calls_by_name": {r["name"]: r["n"] for r in unresolved[:8]},
        },
    }


async def _check_exits(
    service, edit, root, seeds, repo_url, snapshot_id, timeout, checks=None
):
    """When the step changes existing code that guards data (a check whose
    callers read the data it checks; see ``blast_radius.check_exits``), the
    places that read that data without it and send it out of the code:
    ``{"data": [...], "after": n, "sites": {node: {...}}}``, or None. A
    change to a check is a change to who may see the data, and these are
    the ways out it does not cover. Code a step adds guards nothing yet. A
    step on a file or a type changes the declarations it names
    (``parts``), checked together; one naming none names no one check.
    An answer that could not be read (a timeout) is ``{"error": ...}``,
    said on the step's line, never a failed edit."""
    if edit["op"] == "add" or root.get("contract"):
        return None
    if root.get("file_node") or edit.get("parts"):
        named = sorted(
            {
                node["qualified_name"]: node.get("name")
                for node in seeds.values()
                if node.get("qualified_name")
                and not node.get("contract")
                and not node.get("file_node")
            }.items()
        )[:_EXIT_CHECKS]
        if not edit.get("parts"):
            named = []
    else:
        named = [(root.get("qualified_name"), root.get("name"))]
    named = [(q, n) for q, n in named if q]
    if not named:
        return None
    cache = _EXITS_SEEN.setdefault(service, {}).setdefault((repo_url, snapshot_id), {})
    key = tuple(q for q, _ in named)
    if key not in cache:
        try:
            cache[key] = await check_exits(
                service,
                list(key),
                repo_url,
                snapshot_id=snapshot_id,
                timeout=max(timeout or 0, _EXITS_TIMEOUT),
            )
        except Exception as error:  # an answer without exits, never a failed edit
            cache[key] = {
                "data": [],
                "exits": [],
                "after": 0,
                "error": f"{type(error).__name__}: {str(error)[:160]}",
            }
    found = cache[key]
    if checks is not None:
        checks.extend(found.get("checks") or ())
    if found.get("error"):
        return {"error": found["error"], "sites": {}}
    unread = found.get("unread") or []
    if not found["exits"]:
        return {"unread": unread, "sites": {}} if unread else None
    checks = set(found.get("checks") or key)
    names = [n or fmt.short_name(q) for q, n in named if q in checks]
    check = (
        " or ".join(names)
        if len(names) <= 2
        else ", ".join(names[:2]) + f" or {len(names) - 2} more of the changed checks"
    )
    sites = {}
    for way in found["exits"]:
        site = sites.setdefault(
            way["node"],
            {
                "file": way["file"],
                "line": way["line"],
                "name": way["name"],
                "ways": [],
                "data": set(),
            },
        )
        site["ways"].append(way["said"])
        site["data"].add(way["data"])
        if isinstance(way["line"], int) and (
            not isinstance(site["line"], int) or way["line"] < site["line"]
        ):
            site["line"] = way["line"]
    for site in sites.values():
        # ``lead`` is what places reading the same data without the same
        # check share, ``way`` where this one sends it: a listing says the
        # lead once for all of them.
        site["lead"] = f"reads {', '.join(sorted(site.pop('data')))} without {check}"
        site["way"] = "; ".join(site.pop("ways"))
        site["why"] = f"{site['lead']} and {site['way']}"
    answer = {
        "check": check,
        "data": found["data"],
        "after": found["after"],
        "sites": sites,
    }
    if unread:
        answer["unread"] = unread
    return answer


# How many places past a check's direct users a step lists at most,
# whole caller levels at a time, unless the step asks for more levels
# (``reach``).
_DEEPER_SHOWN = 200


async def _deeper_reach(
    service, edit, seeds, checks, found, repo_url, snapshot_id, timeout
):
    """Add to ``found`` (a step's re-test sites) the callers past the direct
    ones that a changed check's decision reaches: those that hand the check,
    or a caller of it, what it is asked about (``passed_on_callers``). A
    tighter check refuses them too, through the record they pass on; a
    caller that only uses the check for records it picks itself ends the
    path. Nearest levels first: whole levels while at most
    ``_DEEPER_SHOWN`` places are added, or ``edit["reach"]`` levels when
    the step asks. ``{"levels": listed levels, "listed": places added,
    "beyond": places past them, "beyond_levels": levels past them}``, or
    None when no caller passes anything on."""
    ids = sorted(
        ident for ident, node in seeds.items() if node.get("qualified_name") in checks
    )
    if not ids:
        return None
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(
            timeout=call_budget.limit(max(timeout or 0, _EXITS_TIMEOUT))
        )
        try:
            levels = await passed_on_callers(tx, ids, repo_url, snapshot_id)
        except Exception as error:  # the step stands without them
            return {"error": f"{type(error).__name__}: {str(error)[:160]}"}
        finally:
            await tx.rollback()
    # Level one is the check's direct users, which the step lists already.
    rest = [
        [row for row in level if row["dependent"] not in found] for level in levels[1:]
    ]
    rest = [level for level in rest if level]
    if not rest:
        return None
    asked = edit.get("reach")
    listed, rows = 0, []
    for depth, level in enumerate(rest):
        if asked is not None:
            if depth >= asked:
                break
        elif len(rows) + len(level) > _DEEPER_SHOWN:
            break
        rows += level
        listed += 1
    for row in rows:
        row.setdefault("type", "PASSES_ON")
        row.setdefault("via", None)
    sites = _sites(rows, edit["id"])
    for node, site in sites.items():
        site["relations"] = {"PASSES_ON"}
        found.setdefault(node, site)
    beyond = rest[listed:]
    return {
        "levels": listed,
        "listed": len(sites),
        "beyond": sum(len(level) for level in beyond),
        "beyond_levels": len(beyond),
    }


# The declarations of one step read as its checks, and how long reading
# where their data goes may take: a large repository's data walks take
# longer than one lookup.
_EXIT_CHECKS = 40
_EXITS_TIMEOUT = 300

# check_exits answers by (service, repository, snapshot) and check: a plan
# replays its steps after every revert or removed step.
_EXITS_SEEN = weakref.WeakKeyDictionary()


def _state(session):
    """Every forced place of the plan, merged, with what covers it."""
    changed = {}
    for ident, state in session["edits"].items():
        for node in state["seeds"]:
            changed.setdefault(node, set()).add(ident)
    places = {}
    for state in session["edits"].values():
        for node, site in state["forced"].items():
            merged = places.setdefault(
                node,
                site
                | {
                    "lines": set(site["lines"]),
                    "relations": set(site["relations"]),
                    "depends_on": set(site["depends_on"]),
                    "via": set(site["via"]),
                    "changed": set(site.get("changed", ())),
                    "edits": set(),
                },
            )
            merged["lines"] |= site["lines"]
            merged["relations"] |= site["relations"]
            merged["depends_on"] |= site["depends_on"]
            merged["via"] |= site["via"]
            merged["changed"] |= site.get("changed", set())
            merged["edits"] |= site["edits"]
    for node, site in places.items():
        site["covered_by"] = changed.get(node, set())
    return places


def _unseen(state):
    unseen = state["unseen"]
    return bool(unseen["ambiguous_calls_naming_it"] or unseen["unlinked_calls_by_name"])


def _layers(session, places):
    """Per layer: its edits, the forced places its edits leave open and its
    blind edits; ``now`` is the highest layer with open places."""
    by_edit = {i: _layer(s["root"]) for i, s in session["edits"].items()}
    out = {}
    for layer in LAYERS:
        edits = [i for i, kind in by_edit.items() if kind == layer]
        open_places = sum(
            1
            for s in places.values()
            if not s["covered_by"] and any(by_edit.get(e) == layer for e in s["edits"])
        )
        blind = [i for i in edits if _unseen(session["edits"][i])]
        out[layer] = {"edits": len(edits), "open_places": open_places}
        if blind:
            out[layer]["blind_edits"] = blind
    now = next((layer for layer in LAYERS if out[layer]["open_places"]), "done")
    return {"now": now, **out}


def _gap_key(session):
    """Gap order: places forced from a higher layer first, then by evidence,
    file and line."""
    rank = {i: LAYERS.index(_layer(s["root"])) for i, s in session["edits"].items()}

    def key(site):
        return (min((rank.get(e, 9) for e in site["edits"]), default=9), _order(site))

    return key


def _coverage(places, session):
    covered = sum(1 for s in places.values() if s["covered_by"])
    blind = sorted(i for i, s in session["edits"].items() if _unseen(s))
    return {
        "forced_places": len(places),
        "covered": covered,
        "not_covered": len(places) - covered,
        # Every forced place is part of the plan: an edit names some, the
        # rest are listed to change with them.
        "text": (
            f"{len(places)} place(s) change with the plan: edits name "
            f"{covered}, the other {len(places) - covered} are listed"
        ),
        "graph_complete_here": not blind,
        **({"blind_edits": blind} if blind else {}),
    }


def _merged(session):
    """The blind spots of every edit, as one state for ``_next``."""
    names, ambiguous = {}, 0
    for state in session["edits"].values():
        ambiguous += state["unseen"]["ambiguous_calls_naming_it"]
        for name, n in state["unseen"]["unlinked_calls_by_name"].items():
            names[name] = names.get(name, 0) + n
    return {
        "unseen": {
            "ambiguous_calls_naming_it": ambiguous,
            "unlinked_calls_by_name": names,
        }
    }


def _session_next(session, gap, new_gaps, dropped=False):
    """``_next`` after an edit is added or dropped, without repeating a
    blind-spot step it has already given: each grep names the next unlinked
    names, and once all were named (or the ambiguous calls were pointed out)
    the step moves on. getPlan and reviewPlan still give every blind spot,
    and completeness still counts them."""
    asked = session.setdefault("asked", {"names": set(), "ambiguous": False})
    merged = _merged(session)["unseen"]
    unseen = {
        "ambiguous_calls_naming_it": (
            0 if asked["ambiguous"] else merged["ambiguous_calls_naming_it"]
        ),
        "unlinked_calls_by_name": {
            n: c
            for n, c in merged["unlinked_calls_by_name"].items()
            if n not in asked["names"]
        },
    }
    said = _next(
        gap, new_gaps, {"unseen": unseen}, dropped=dropped, key=_gap_key(session)
    )
    if said.startswith("Grep for calls named "):
        asked["names"].update(sorted(unseen["unlinked_calls_by_name"])[:4])
    elif said.startswith("Some calls could be this declaration"):
        asked["ambiguous"] = True
    else:
        said = _start_left(session, said)
    return said


def _covers(root, item):
    """Whether an edit's resolved target is one of the plan's start items:
    the library itself, or a contract of the group."""
    name = root.get("name") or ""
    if "package" in item:
        return name == item["package"]
    owner = item["owner"]
    return owner in (name, root.get("service"), root.get("table")) or (
        name.startswith(owner + "/")
    )


_START_LEFT = "The plan title also names "


def _start_uncovered(session):
    """The start items (contract groups and libraries the plan title names)
    that no edit covers yet."""
    roots = [s["root"] for s in session["edits"].values()]
    return [
        i for i in session.get("start") or [] if not any(_covers(r, i) for r in roots)
    ]


def _start_left(session, said):
    """Once the plan has an edit for every contract group its title named
    (or has nothing open), name once the start items no edit covers yet:
    a plan that works through the contracts one by one forgets the
    libraries listed beside them."""
    left = _start_uncovered(session)
    asked = session["asked"].setdefault("start", set())
    pending = [i for i in left if i["says"] not in asked]
    groups_open = any("owner" in i for i in left)
    if not pending or (groups_open and not said.startswith("Nothing open")):
        return said
    asked.update(i["says"] for i in pending)
    return (
        _START_LEFT
        + "; ".join(i["says"] for i in pending)
        + ", and no edit covers them yet. If the change replaces or removes "
        "any of them, add those edits together in one addPlanEdit call with "
        "targets=[...]. Then: " + said
    )


_OPS = {
    "change_signature": "change the signature of",
    "change_behaviour": "change the behaviour of",
    "remove": "remove",
    "rename": "rename",
    "move": "move",
    "replace": "replace",
    "deprecate": "deprecate",
    "add": "add",
}
_LAYER_WORDS = {
    "services_and_contracts": "services and contracts",
    "components": "files and components",
    "edits": "declarations",
}
# A place whose own declaration changes with what it uses: the agent edits
# its signature, not just its body.
_OWN_SIGNATURE = {"IMPLEMENTS", "INHERITS_FROM", "SIGNATURE_USES", "HANDLES"}


def _place(site):
    words, rank = fmt.mechanism(
        site["relations"],
        site.get("changed") or site["depends_on"],
        ", ".join(sorted(site["via"])) or None,
    )
    line = min(site["lines"]) if site["lines"] else site.get("declared_at")
    return fmt.Place(
        file=site["file"],
        line=line,
        name=site["name"] or site["file"] or "?",
        mechanism=words,
        rank=rank,
        component=site.get("component"),
        generated=bool(site.get("generated")),
        test=_is_test(site["file"] or ""),
    )


def _places(sites):
    return [_place(s) for s in sorted(sites, key=_order)]


def _edit_line(ident, state):
    """``e2: replace google.golang.org/grpc with connectrpc.com/connect (new)``."""
    root = state["root"]
    name = (
        root.get("name")
        or fmt.short_name(root.get("qualified_name"))
        or state["target"]
    )
    text = f"{ident}: {_OPS.get(state['edit']['op'], state['edit']['op'])} {name}"
    if root.get("file") and root.get("file") != name:
        text += f" ({root['file']}{':' + str(root['start_line']) if root.get('start_line') else ''})"
    replacement = state.get("replacement")
    if replacement:
        text += f" with {replacement['name']}"
        if replacement.get("status") == "new":
            text += " (new)"
    if state["edit"].get("parts"):
        text += f" (changing {', '.join(state['edit']['parts'])} only)"
    elif state.get("members"):
        members = state["members"]
        shown = ", ".join(members[:_MEMBERS_SHOWN])
        more = (
            f" and {len(members) - _MEMBERS_SHOWN} more"
            if len(members) > _MEMBERS_SHOWN
            else ""
        )
        text += f" with its {len(members)} members ({shown}{more})"
    if state.get("alike"):
        named = ", ".join(_alike_text(a) for a in state["alike"])
        text += (
            f" (also named alike: {named}; target one of these if it is what changes)"
        )
    if state["forced"]:
        text += f": breaks {fmt.counted(_places(state['forced'].values()))}"
    if state.get("retest_parts"):
        stay = {n for users in state["retest_parts"].values() for n in users}
        text += (
            f"; {len(stay)} more use only parts that stay "
            + "("
            + ", ".join(
                f"{part} {len(users)}"
                for part, users in sorted(state["retest_parts"].items())
            )
            + "): re-test them"
        )
    elif state["retest"]:
        text += f": {fmt.counted(_places(state['retest'].values()))} to re-test"
    exits = state.get("exits") or {}
    if exits.get("error"):
        text += f"; where the data it checks goes could not be read ({exits['error']})"
    elif exits.get("sites"):
        text += (
            f"; {len(exits['sites'])} places read the data it checks without it "
            "and send it out (listed as skipping the changed check)"
        )
    if exits.get("unread"):
        text += (
            "; where the data of "
            + ", ".join(exits["unread"])
            + " goes could not be read in time (name those on a step of their own)"
        )
    deeper = state.get("deeper") or {}
    if deeper.get("error"):
        text += (
            "; the callers that hand the check what it decides on could not "
            f"be read ({deeper['error']})"
        )
    elif deeper:
        if deeper["listed"]:
            text += (
                f"; {deeper['listed']} callers in {deeper['levels']} level(s) "
                "past its direct users hand it what it decides on (listed to "
                "re-test)"
            )
        if deeper["beyond"]:
            text += (
                f"; {deeper['beyond']} more in {deeper['beyond_levels']} "
                "level(s) beyond: pass reach (caller levels) on this step to "
                "list them"
            )
    return text


def _alike_text(alike):
    kind = alike.get("kind") or ""
    text = f"{alike['name']} ({_KIND_WORDS.get(kind, kind.lower() or 'declaration')}"
    if alike.get("file"):
        text += f", {alike['file']}"
        if alike.get("line"):
            text += f":{alike['line']}"
    return text + ")"


def _call(site):
    place = _place(site)
    op = (
        "change_signature"
        if site["relations"] & _OWN_SIGNATURE
        or (
            (site.get("kind") or "").lower()
            in ("field", "struct", "interface", "class")
        )
        else "change_behaviour"
    )
    return f'addPlanEdit(op="{op}", target="{place.where}")'


# Lines in one paste block; the rest are listed by component.
PASTE = 300


def _paste(places, session_id, *, group=None, per_group=fmt.PER_GROUP):
    """The places as one block to paste into an answer. With ``group``,
    every place of that group, one per line; otherwise every place, one per
    line up to ``PASTE`` places and one line per file past that."""
    places = list(places)
    if group is not None:
        listed = [p for p in fmt.groups(places, per_group).get(group, ()) if p.file]
        return fmt.paste(listed, total=len(listed))
    listed = [p for p in places if not p.generated and not p.test and p.file]
    if len(listed) > PASTE:
        return fmt.paste_by_file(listed)
    return fmt.paste(listed, total=len(listed))


def _ask(session_id):
    return lambda group: f'getPlan(session_id="{session_id}", group="{group}")'


def _complete(session):
    merged = _merged(session)["unseen"]
    return fmt.completeness(
        unlinked=merged["unlinked_calls_by_name"],
        ambiguous=merged["ambiguous_calls_naming_it"],
    )


def _step(session, places):
    """Where the top-down walk stands, in words."""
    layers = _layers(session, places)
    open_ = [
        f"{_LAYER_WORDS[name]} {layers[name]['open_places']}"
        for name in LAYERS
        if layers[name]["open_places"]
    ]
    if not open_:
        return "Every layer is closed."
    return (
        f"Work top down: close the {_LAYER_WORDS[layers['now']]} first. "
        f"Open places by layer: {', '.join(open_)}."
    )


def _hand_first(sites, key):
    """Sites in order, hand-written ones first: generated code is
    regenerated, not edited, so it is never the next edit."""
    return sorted(
        sites,
        key=lambda s: (bool(s.get("generated")), _is_test(s["file"] or ""), key(s)),
    )


# Past this many places to change, the next step is to list them, not to
# add an edit for each: an edit per place is a review loop, not a plan.
_LIST_PAST = 20

_LIST_THEM = (
    "{n} places must change with the plan's edits, each listed in paste: put "
    "every line in the plan. Add an edit only where a place's own change "
    "reaches further (a signature it changes, a value it stops sending); "
    "add those together in one addPlanEdit call with targets=[...]."
)


def _next(gap, new_gaps, state, dropped=False, key=_order):
    new_gaps = [s for s in new_gaps if not s.get("generated")]
    gap = [s for s in gap if not s.get("generated")]
    if len(gap) > _LIST_PAST and (state is None or not _unseen(state)):
        return _LIST_THEM.format(n=len(gap))
    if new_gaps:
        hand = _hand_first(new_gaps, key)
        first = hand[0]
        more = (
            f" To add edits for several places at once, pass targets=[...] "
            f"({len(hand)} are new here)."
            if len(hand) > 1
            else ""
        )
        return (
            f"{_call(first)}: {first['name']} must change with "
            f"{', '.join(sorted(first['edits']))} and nothing in the plan "
            f"covers it.{more}"
        )
    if state is not None and _unseen(state):
        names = sorted(state["unseen"]["unlinked_calls_by_name"])
        if names:
            return (
                "Grep for calls named "
                + ", ".join(names[:4])
                + " that the graph could not link; add edits for all the real "
                "users together in one addPlanEdit call with targets=[...]."
            )
        return (
            "Some calls could be this declaration or another of the same name; "
            "check them before trusting the coverage."
        )
    if gap:
        first = _hand_first(gap, key)[0]
        return (
            f"{_call(first)}: {len(gap)} place(s) still must change and no edit "
            f"covers them; {first['name']} is first."
        )
    return (
        "Nothing open. Add the next change, or run checkPlan for everything to "
        "re-test before moving on."
        if not dropped
        else "Nothing open after the drop."
    )


def _answer(session, before, places, extra):
    """What changed in the plan since ``before``: covered now, reopened, and
    where the plan stands."""
    gap_before = {n for n, s in before.items() if not s["covered_by"]}
    gap_now = [s for s in places.values() if not s["covered_by"]]
    covered = [s for n, s in places.items() if s["covered_by"] and n in gap_before]
    reopened = [
        s
        for n, s in places.items()
        if not s["covered_by"] and n in before and n not in gap_before
    ]
    total = len(places)
    out = {
        "session_id": session["id"],
        **extra,
        "plan_now": (
            f"The plan must change {fmt.counted(_places(places.values()))}; "
            f"its edits name {total - len(gap_now)}, {len(gap_now)} more must "
            "change with them (each listed: it belongs in the plan)."
            if total
            else "The plan forces no place outside its own edits yet."
        ),
    }
    if covered:
        out["now_covered"] = [p.line_text() for p in _places(covered)]
    if reopened:
        out["reopened"] = fmt.grouped(_places(reopened), ask=_ask(session["id"]))
    out["step"] = _step(session, places)
    return out


async def open_plan(
    service, repo_url, *, snapshot_id, title=None, edits=None, timeout=30
):
    """Start a plan session on one complete snapshot, optionally with edits
    (each added as by ``add_edit``)."""
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
        finally:
            await tx.rollback()
    store = _sessions(service)
    while len(store) >= MAX_SESSIONS:
        store.popitem(last=False)
    ident = "plan-" + uuid4().hex[:12]
    store[ident] = {
        "id": ident,
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "title": title if isinstance(title, str) else None,
        "edits": {},
        "numbered": 0,
        "timeout": timeout,
    }
    answers = []
    if edits:
        _, edits = parse_plan({"edits": list(edits)})
        if len(edits) > MAX_EDITS:
            raise ValueError(f"a plan holds at most {MAX_EDITS} edits")
        # Each edit's read is independent of the others: read a few at once,
        # then add them in order.
        limit = asyncio.Semaphore(_READS)

        async def read(edit):
            async with limit:
                try:
                    return await _read_edit(
                        service, edit, repo_url, snapshot_id, timeout
                    )
                except ValueError:
                    return None

        read_ahead = await asyncio.gather(*(read(e) for e in edits))
        store[ident]["read_ahead"] = {
            e["id"]: state for e, state in zip(edits, read_ahead) if state
        }
    for edit in edits or ():
        answers.append(await add_edit(service, ident, edit))
    store[ident].pop("read_ahead", None)
    out = plan_status(service, ident)
    if not edits and title:
        start = await _start(service, repo_url, snapshot_id, title, timeout)
        if start:
            store[ident]["start"] = start.pop("_items")
            out["start"] = start
            out["next"] = start["next"]
    refused = [
        a for a in answers if "did_you_mean" in a or a.get("status") == "unknown_target"
    ]
    if refused:
        out["not_added"] = [
            {k: a[k] for k in ("edit", "says", "did_you_mean") if k in a}
            for a in refused
        ]
    return out


async def _candidates(service, session, target):
    """What an unknown target could have meant, as targets to copy."""
    words = [w for w in re.split(r"[^A-Za-z0-9_]+", target) if len(w) > 2]
    if not words:
        return []
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as neo:
        tx = await neo.begin_transaction(timeout=session["timeout"])
        try:
            rows = []
            # Names holding every word of the target, else its last word.
            for wanted in ([w.lower() for w in words], [words[-1].lower()]):
                rows = await _rows(
                    tx,
                    _CANDIDATES,
                    words=wanted,
                    **_scope(session["repo_url"], session["snapshot_id"]),
                )
                if rows:
                    break
        finally:
            await tx.rollback()
    wanted = [w.lower() for w in words]

    def score(row):
        name = row["name"].lower()
        return (
            -sum(w in name for w in wanted),
            row["kind"] not in _NAMED,
            "test" in row["file"].lower(),
            len(name),
            name,
        )

    out = []
    for row in sorted(rows, key=score):
        if row["kind"] in _NAMED or not row["file"]:
            out.append(f"{row['name']} ({_kind_words(row['kind'])})")
        else:
            where = f"{row['file']}:{row['line']}" if row["line"] else row["file"]
            out.append(f"{where} ({row['name']}, {_kind_words(row['kind'])})")
    return out


# Targets named by their name rather than their place: contracts and packages.
_NAMED = {
    "GrpcMethod",
    "HttpRoute",
    "GraphqlField",
    "DbTable",
    "DbColumn",
    "ExternalPackage",
}


def _kind_words(kind):
    return {
        "GrpcMethod": "gRPC method",
        "HttpRoute": "HTTP route",
        "GraphqlField": "GraphQL field",
        "DbTable": "table",
        "DbColumn": "column",
        "ExternalPackage": "package",
        "TypeAlias": "type",
    }.get(kind, (kind or "declaration").lower())


async def add_edit(service, session_id, edit):
    """Add one typed edit and answer with what it changes in the plan."""
    session = _session(service, session_id)
    if len(session["edits"]) >= MAX_EDITS:
        raise ValueError(f"a plan holds at most {MAX_EDITS} edits")
    if isinstance(edit, dict) and "id" not in edit:
        session["numbered"] += 1
        while f"e{session['numbered']}" in session["edits"]:
            session["numbered"] += 1
        edit = {**edit, "id": f"e{session['numbered']}"}
    _, (parsed,) = parse_plan({"edits": [edit]})
    if parsed["id"] in session["edits"]:
        raise ValueError(f"the plan already has an edit {parsed['id']}")
    try:
        state = session.get("read_ahead", {}).get(parsed["id"]) or await _read_step(
            service,
            parsed,
            session["repo_url"],
            session["snapshot_id"],
            session["timeout"],
        )
    except SlowStep as error:
        return {
            "session_id": session["id"],
            "edit": parsed["id"],
            "status": "too_slow",
            "error": str(error),
        }
    except UnknownParts as error:
        return {
            "session_id": session["id"],
            "edit": parsed["id"],
            "status": "unknown_part",
            "error": str(error),
        }
    except ValueError as error:
        guess = fmt.did_you_mean(
            parsed["target"], await _candidates(service, session, parsed["target"])
        )
        return {
            "session_id": session["id"],
            "edit": parsed["id"],
            "status": "unknown_target",
            **guess,
            "reason": str(error)[:500],
            "next": (
                f'addPlanEdit(op="{parsed["op"]}", target="'
                + guess["did_you_mean"][0].split(" (")[0]
                + '")'
                if guess.get("did_you_mean")
                else guess["next"]
            ),
        }
    before = _state(session)
    session["edits"][parsed["id"]] = state
    places = _state(session)
    new_gaps = [
        s
        for n, s in places.items()
        if not s["covered_by"] and n not in before and parsed["id"] in s["edits"]
    ]
    already = [
        s for n, s in places.items() if parsed["id"] in s["edits"] and n in before
    ]
    says = _edit_line(parsed["id"], state) + "."
    if already:
        says += (
            f" {len(already)} of them were already in the plan; "
            f"{len(new_gaps)} are new to it."
        )
    answer = _answer(session, before, places, {"edit": parsed["id"], "says": says})
    ask = _ask(session["id"])
    if new_gaps:
        answer["must_change"] = fmt.grouped(_places(new_gaps), ask=ask)

    # The places to re-test are this edit's own, not the plan's open places:
    # a cut list points at its own paste, which holds every one.
    def ask_retest(group):
        return "every one is in retest_paste"

    retest = None
    if state.get("inside"):
        where = state["inside"]
        answer["says"] = (
            answer.get("says", says)
            + f" The add's place is inside the existing {where.get('kind') or 'declaration'} "
            f"{where.get('name')} ({where.get('file')}:{where.get('line')}), "
            "so it changes that declaration's behaviour: its users are listed "
            "to re-test. If its signature changes too, add change_signature "
            "on it; for a new declaration, target its new name instead."
        )
    if parsed["op"] not in BREAKING and state["retest"]:
        key = "to_migrate_later" if parsed["op"] == "deprecate" else "retest"
        retest = _places(state["retest"].values())
        answer[key] = fmt.grouped(retest, ask=ask_retest)
    if state.get("retest_parts"):
        stay = {}
        for users in state["retest_parts"].values():
            stay.update(users)
        retest = _places(stay.values())
        answer["retest"] = fmt.grouped(retest, ask=ask_retest)
    if retest:
        answer["retest_paste"] = _paste(retest, session["id"])
    # A behaviour change that crosses a contract (a route's or RPC's other
    # side) surfaces where that side's code is used, not at the thin client
    # function that requests it: its callers, up to where they start, are
    # re-tested too, as getBlastRadius walks them.
    crosses = state["root"].get("contract") or any(
        s.get("via") for s in state["retest"].values()
    )
    if parsed["op"] not in BREAKING and crosses:
        try:
            radius = await blast_radius(
                service,
                state["target"],
                session["repo_url"],
                snapshot_id=session["snapshot_id"],
                timeout=session["timeout"],
                failure=False,
            )
        except Exception as error:
            # The step stands; only this list could not be read.
            if not _timed_out(error):
                raise
            radius = {}
            answer["retest_across_contract"] = {
                "says": (
                    "The change crosses a contract, but where its other side "
                    "is used could not be read in time: getBlastRadius on the "
                    "target lists it."
                )
            }
        if radius.get("paste"):
            answer["retest_across_contract"] = {
                "says": (
                    "The change crosses a contract: these places use its "
                    "other side, through its callers up to where they start; "
                    "re-test them too (not forced)."
                ),
                "paste": radius["paste"],
            }
    copied = _copied_from(state, places)
    if copied:
        answer["copied_from"] = copied
    answer["complete"] = _complete(session)
    answer["next"] = _session_next(
        session, [s for s in places.values() if not s["covered_by"]], new_gaps
    )
    if new_gaps:
        answer["paste"] = _paste(_places(new_gaps), session["id"])
    return json.loads(json.dumps(answer))


def _copied_from(state, places):
    """The other readers of the values an edit's fields hold copies of, as
    a hint: the plan does not need them, but they read the same datum."""
    readers = [
        s
        for n, s in (state.get("copy_readers") or {}).items()
        if n not in places and not _is_test(s["file"] or "")
    ]
    if not readers:
        return None
    listed = _places(readers)
    sources = sorted({c for s in readers for c in s["changed"]})
    shown = ", ".join(sources[:4])
    more = f" and {len(sources) - 4} more" if len(sources) > 4 else ""
    return {
        "says": (
            f"Other readers of the copied-from value: the edit changes a copy "
            f"of {shown}{more}, which {fmt.counted(listed)} also read "
            "(besides the copy). They are not in the plan and need no change "
            "unless the copied datum itself changes (its meaning, type or "
            "source); check them if it does."
        ),
        "places": fmt.grouped(
            listed,
            ask=lambda group: "the others read the same fields",
            per_group=_COPY_READERS_SHOWN,
        ),
    }


async def add_edits(service, session_id, edits, *, brief=False):
    """Add several edits in one call: their files read at once, then added
    in order. The answer is the last edit's, with every edit's line under
    ``added`` and every new place under ``must_change`` and ``paste``.
    ``brief`` answers with a short acknowledgement instead: the edit ids
    added, how many places are new and how many the plan must still change
    (getPlan lists them), completeness and the next step."""
    session = _session(service, session_id)
    edits = [dict(e) for e in edits]
    if len(session["edits"]) + len(edits) > MAX_EDITS:
        raise ValueError(f"a plan holds at most {MAX_EDITS} edits")
    for edit in edits:
        if "id" not in edit:
            session["numbered"] += 1
            while f"e{session['numbered']}" in session["edits"]:
                session["numbered"] += 1
            edit["id"] = f"e{session['numbered']}"
    _, parsed = parse_plan({"edits": edits})
    limit = asyncio.Semaphore(_READS)

    async def read(edit):
        async with limit:
            try:
                return await _read_edit(
                    service,
                    edit,
                    session["repo_url"],
                    session["snapshot_id"],
                    call_budget.limit(session["timeout"]),
                )
            except ValueError:
                return None
            except Exception as error:
                # Read again, alone and under a longer limit, when added.
                if _timed_out(error):
                    return None
                raise

    states = await asyncio.gather(*(read(e) for e in parsed))
    session["read_ahead"] = {e["id"]: st for e, st in zip(parsed, states) if st}
    before = _state(session)
    answers = []
    try:
        for edit in parsed:
            answers.append(await add_edit(service, session_id, edit))
    finally:
        session.pop("read_ahead", None)
    answer = dict(answers[-1])
    answer.pop("edit", None)
    # The start reminder is given once: keep it if an earlier edit got it.
    reminder = [a["next"] for a in answers if a.get("next", "").startswith(_START_LEFT)]
    if reminder and not answer.get("next", "").startswith(_START_LEFT):
        answer["next"] = reminder[0]
    answer["added"] = [
        a.get("says")
        for a in answers
        if "did_you_mean" not in a and a.get("status") != "too_slow"
    ]
    refused = [
        {k: a[k] for k in ("edit", "says", "did_you_mean", "error") if k in a}
        for a in answers
        if "did_you_mean" in a or a.get("status") in ("unknown_target", "too_slow")
    ]
    if refused:
        answer["not_added"] = refused
    places = _state(session)
    new_gaps = [
        st for n, st in places.items() if not st["covered_by"] and n not in before
    ]
    readers = {}
    for edit in parsed:
        state = session["edits"].get(edit["id"])
        if state is not None:
            readers.update(state.get("copy_readers") or {})
    copied = _copied_from({"copy_readers": readers}, places)
    if brief:
        out = _brief(session, answers, answer, places, new_gaps)
        if copied:
            out["copied_from"] = copied
        return json.loads(json.dumps(out))
    answer.pop("must_change", None)
    answer.pop("paste", None)
    if new_gaps:
        answer["must_change"] = fmt.grouped(_places(new_gaps), ask=_ask(session["id"]))
        answer["paste"] = _paste(_places(new_gaps), session["id"])
    answer["says"] = (
        f"Added {len(answer['added'])} edit(s); {len(new_gaps)} new place(s) "
        "must change with them, listed."
    )
    answer.pop("copied_from", None)
    if copied:
        answer["copied_from"] = copied
    return json.loads(json.dumps(answer))


def _brief(session, answers, answer, places, new_gaps):
    """A short acknowledgement of edits added together: what was added,
    what was not, and how much is still open, with the open places left to
    getPlan."""
    added = [a["edit"] for a in answers if a.get("edit") and "status" not in a]
    gap = sum(1 for st in places.values() if not st["covered_by"])
    out = {
        "session_id": session["id"],
        "says": (
            f"Added {len(added)} edit(s). {len(new_gaps)} new place(s) must "
            f"change with them; {gap} place(s) in all are still open"
            + (f' (getPlan(session_id="{session["id"]}") lists them).' if gap else ".")
        ),
        "added": added,
        "new_places": len(new_gaps),
        "open_places": gap,
    }
    if answer.get("not_added"):
        out["not_added"] = answer["not_added"]
    out["complete"] = answer.get("complete")
    # The next step after the last edit that was added, not after a refused
    # one; the start reminder is given once, as in the long answer.
    ok = [a for a in answers if "status" not in a]
    out["next"] = ok[-1].get("next") if ok else answer.get("next")
    reminder = [a["next"] for a in ok if a.get("next", "").startswith(_START_LEFT)]
    if reminder and not out["next"].startswith(_START_LEFT):
        out["next"] = reminder[0]
    return out


async def drop_edit(service, session_id, edit_id):
    """Drop one edit and answer with the places that reopen or close."""
    session = _session(service, session_id)
    if edit_id not in session["edits"]:
        raise ValueError(f"the plan has no edit {edit_id!r}")
    before = _state(session)
    line = _edit_line(edit_id, session["edits"][edit_id])
    del session["edits"][edit_id]
    places = _state(session)
    gone = sum(1 for n in before if n not in places)
    says = f"Dropped {line}."
    if gone:
        says += f" {gone} place(s) no longer need to change."
    answer = _answer(session, before, places, {"dropped": edit_id, "says": says})
    answer["complete"] = _complete(session)
    gap = [s for s in places.values() if not s["covered_by"]]
    answer["next"] = _session_next(session, gap, [], dropped=True)
    return json.loads(json.dumps(answer))


def plan_status(service, session_id, *, max_items=50, group=None):
    """The whole plan: its edits, what it must change, what is still open
    (by component; ``group`` lists one component in full) and the next step."""
    session = _session(service, session_id)
    places = _state(session)
    gap = sorted(
        (s for s in places.values() if not s["covered_by"]), key=_gap_key(session)
    )
    edits = session["edits"]
    if not edits:
        says = "The plan has no edits yet."
    else:
        says = (
            f"{len(edits)} edit(s). The plan must change "
            f"{fmt.counted(_places(places.values()))}; "
            f"its edits name {len(places) - len(gap)}, {len(gap)} more must "
            "change with them (each listed: it belongs in the plan)."
        )
    out = {
        "session_id": session["id"],
        **({"title": session["title"]} if session["title"] else {}),
        "says": says,
        "edits": [_edit_line(i, state) for i, state in edits.items()],
    }
    if gap:
        out["open"] = fmt.grouped(
            _places(gap), ask=_ask(session["id"]), per_group=max_items, group=group
        )
        out["step"] = _step(session, places)
    out["complete"] = _complete(session)
    out["next"] = _next(gap, [], _merged(session), key=_gap_key(session))
    if gap:
        out["paste"] = _paste(
            _places(gap), session["id"], group=group, per_group=max_items
        )
    out["plan"] = {
        "title": session["title"],
        "edits": [state["edit"] for state in edits.values()],
    }
    return json.loads(json.dumps(out))


def _whole_plan(session, places):
    """Every place in the plan, as a review lists it to report: what each
    edit changes (its target, and the members a remove, move or replace
    takes with it), every place the edits force, open or covered, and the
    places each edit leaves to re-test. A plan that covers its places has
    no open list left, and the places its edits named one by one fall out
    of a long answer; the review keeps them all in one block."""
    sites = {**places}
    for state in session["edits"].values():
        sites.update(state["retest"])
        for users in (state.get("retest_parts") or {}).values():
            sites.update(users)
    out = _places(sites.values())
    for state in session["edits"].values():
        root = state["root"]
        if not root.get("file"):
            continue
        name = root.get("name") or root["file"]
        out.append(
            fmt.Place(
                file=root["file"],
                line=root.get("start_line"),
                name=name,
                mechanism="",
                test=_is_test(root["file"]),
            )
        )
        if state["edit"]["op"] in ("remove", "move", "replace") and not state[
            "edit"
        ].get("parts"):
            out.extend(
                fmt.Place(file=root["file"], line=None, name=member, mechanism="")
                for member in state.get("members") or ()
            )
    return out


def _whole_paste(session, places):
    whole = _whole_plan(session, places)
    return fmt.paste_by_file(whole) if whole else None


def _status(service, session_id):
    """The plan as data, for reviewPlan: edits as resolved, coverage, layers,
    gap items and the next step."""
    session = _session(service, session_id)
    places = _state(session)
    gap = sorted(
        (s for s in places.values() if not s["covered_by"]), key=_gap_key(session)
    )
    return json.loads(
        json.dumps(
            {
                "edits": [
                    {
                        "id": ident,
                        "op": state["edit"]["op"],
                        "target": state["edit"]["target"],
                        "resolved": _short(state["root"]),
                        "layer": _layer(state["root"]),
                        "line": _edit_line(ident, state),
                    }
                    for ident, state in session["edits"].items()
                ],
                "coverage": _coverage(places, session),
                "layers": _layers(session, places),
                "plan": {
                    "title": session["title"],
                    "edits": [s["edit"] for s in session["edits"].values()],
                },
                "next": _next(gap, [], _merged(session), key=_gap_key(session)),
                # The open places as an agent reads them, by component,
                # generated code apart by file.
                "open": fmt.grouped(
                    _places(gap), ask=_ask(session["id"]), per_group=10**6
                ),
                "complete": _complete(session),
                "paste": _whole_paste(session, places),
            }
        )
    )


_VERDICT_WORDS = {
    "gaps": "The plan misses places that must change.",
    "not_fully_checked": "No missed place was found, but some calls could not be linked.",
    "no_known_gaps": "The plan covers every place that must change.",
    "invalid_plan": "Some edits name nothing in this snapshot.",
}


def _retest_words(retest):
    """``re-test 412 places in 61 files; reaches 3 HTTP routes, 1 job``."""
    if not retest or not retest.get("dependents"):
        return None
    text = (
        f"re-test {fmt._plural(retest['dependents'], 'place')} in "
        f"{fmt._plural(retest.get('files', 0), 'file')}"
    )
    entry = retest.get("entry_points") or {}
    if entry:
        text += "; reaches " + ", ".join(
            fmt._plural(n, kind.replace("_", " ")) for kind, n in entry.items()
        )
    return text


async def check(
    service, plan, repo_url, *, snapshot_id, group=None, max_items=50, timeout=30
):
    """checkPlan as an agent reads it: whether the plan misses anything, each
    edit in one line with its re-test scope, the missed places by component,
    whether that is complete, the next edit to add and the places to copy.

    The plan is read in a throwaway session and never stored."""
    title, edits = parse_plan(plan)
    opened = await open_plan(
        service,
        repo_url,
        snapshot_id=snapshot_id,
        title=title,
        edits=edits,
        timeout=timeout,
    )
    ident = opened["session_id"]
    try:
        session = _session(service, ident)
        places = _state(session)
        key = _gap_key(session)
        gap = sorted((s for s in places.values() if not s["covered_by"]), key=key)
        lines = {i: _edit_line(i, state) for i, state in session["edits"].items()}
        merged = _merged(session)
        complete = _complete(session)
        step = _step(session, places) if gap else None
        nxt = _next(gap, [], merged, key=key)
        kept = [state["edit"] for state in session["edits"].values()]
    finally:
        _sessions(service).pop(ident, None)

    def ask(name):
        return f'checkPlan(the same edits, group="{name}")'

    report = None
    if kept:
        report = await check_plan(
            service,
            {"title": title, "edits": kept},
            repo_url,
            snapshot_id=snapshot_id,
            max_sites=1,
            timeout=timeout,
        )
    retest = {e["id"]: e.get("retest") for e in (report or {}).get("edits", ())}
    edit_lines = []
    for edit in edits:
        if edit["id"] in lines:
            text = lines[edit["id"]]
            words = (
                _retest_words(retest.get(edit["id"]))
                if edit["op"] not in BREAKING
                else None
            )
            if words:
                # The walk's scope replaces the one-hop count.
                text = re.sub(r": [^:]* to re-test$", "", text) + f": {words}"
            edit_lines.append(text)
        elif edit["op"] == "add":
            edit_lines.append(f"{edit['id']}: add {edit['target']} (new, not checked)")
    not_added = opened.get("not_added", [])
    if not_added:
        verdict = "invalid_plan"
    elif gap:
        verdict = "gaps"
    elif _unseen(merged):
        verdict = "not_fully_checked"
    else:
        verdict = "no_known_gaps"
    must = len(places)
    if verdict == "gaps":
        says = (
            f"{fmt.counted(_places(gap))} must change with the plan's edits "
            f"and are listed (each belongs in the plan); the edits name "
            f"{must - len(gap)} of {must}."
        )
        says = says[0].upper() + says[1:]
    elif must:
        says = f"{_VERDICT_WORDS[verdict]} Its edits cover all {must}."
    else:
        says = _VERDICT_WORDS[verdict]
    out = {"verdict": verdict, "says": says}
    if title:
        out["title"] = title
    out["edits"] = edit_lines
    if not_added:
        out["not_added"] = not_added
    if gap:
        out["missed"] = fmt.grouped(
            _places(gap), ask=ask, per_group=max_items, group=group
        )
        out["step"] = step
    out["complete"] = complete
    # Without a session the next edit goes into the plan's own list.
    out["next"] = re.sub(
        r'addPlanEdit\(op="(\w+)", target="([^"]*)"(, replacement="[^"]*")?\)',
        lambda m: (
            f'Add {{"op": "{m[1]}", "target": "{m[2]}"'
            + (', "replacement": "..."' if m[3] else "")
            + "} to the edits and check again"
        ),
        nxt,
    ).replace("run checkPlan for", "read the re-test scope above for")
    if gap:
        out["paste"] = _paste(_places(gap), None, group=group, per_group=max_items)
    return json.loads(json.dumps(out))
