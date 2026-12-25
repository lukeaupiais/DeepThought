"""Everything a change can reach, up to the entry points that run it.

``blast_radius`` walks the stored graph backwards from a declaration, a file
or a contract, breadth first. One hop is a caller (CALLS), an interface or
base method whose calls can run it (DISPATCHES_TO), a declaration that passes
it as a value (REFERENCES_FUNCTION), a pytest test or fixture requesting it
(USES_FIXTURE) or a FastAPI endpoint depending on it (USES_DEPENDENCY). Across
services, a handler's route and its clients (HANDLES, then REQUESTS), a
publisher's destination and its consumers (PUBLISHES, then CONSUMES) and a
writer's table or column and its readers (WRITES, then READS;
WRITES_COLUMN, then READS_COLUMN) are hops too, and a
datastore's users (USES_DATASTORE) and the client address that points it at
a deployed service (ADDRESSED_BY a configuration key or environment
variable, which NAMES_SERVICE), and the code that raises a typed error code
and the code that reacts to it (RAISES, then CATCHES), so a change
behind an HTTP or gRPC handler reaches the code in other services that calls
it. Forwards, a caller that passes a function literal to a reached
declaration runs what the literal calls inside it (``lock.using(k, () =>
job.run())``): an interface method called there reaches the
implementations it dispatches to (RUNS), the jobs run inside a lock.
Breadth first, each declaration is reached once, by a shortest chain, so
the walk is linear in what it reaches and can go far deeper than a
path-enumerating query.

The answer is compact on purpose. It counts what depends on the change, by
depth and by kind of entry point, and lists the entry points with the chain
from each to the change: the handlers of routes and RPCs, message consumers,
tests, ``main`` functions, UI component files, module-level code, and
declarations nothing in the graph calls (an exported API, a framework
callback). Its ``completeness`` says what the walk could not see: calls that
name a declaration on these chains but that no rule linked (ambiguous ones
listing it as a candidate, and unresolved ones with its name), and whether
the depth or size limit cut the walk.
"""

import asyncio
from collections import OrderedDict, defaultdict
import contextlib
import contextvars
import math
import os
import json
import re
from pathlib import PurePosixPath
import weakref

from . import answer_format as fmt
from ..common import call_budget
from ..analysis.engine.edge_coverage import EXTERNAL_REASONS
from . import impact_groups
from . import suspects
from . import snapshot_store
from ..analysis.adapters.frameworks.observability import libraries as observability
from ..core.source_roles import source_roles
from ..analysis.tools.components.manifests import PACKAGE_KINDS

# ``tree-sitter.function-literal-value``: code holding a named function
# literal (``syntax.function_literal``) as a value.
LITERAL_VALUE = "tree-sitter.function-literal-value"

# From the dependent's side to what it depends on.
BACKWARD = (
    "CALLS",
    "DISPATCHES_TO",
    "REFERENCES_FUNCTION",
    "USES_FIXTURE",
    "USES_DEPENDENCY",
    "REQUESTS",
    "CONSUMES",
    "READS",
    # A column's readers (from a column the change writes).
    "READS_COLUMN",
    "USES_DATASTORE",
    # A pub/sub channel on a datastore: its subscribers (CONSUMES) and,
    # from the datastore, its publishers (PUBLISHES_ON) depend on it.
    "ON_DATASTORE",
    # The store's Datastore at one address, or of unknown address: from the
    # store, every one of them.
    "INSTANCE_OF",
    # Tables of the same name that packages use with no creator in the
    # repository: possibly one shared table (name_matched), both ways.
    "POSSIBLY_SHARED",
    # A datastore client built from a configuration key or an environment
    # variable, whose deployed value names a service.
    "ADDRESSED_BY",
    "NAMES_SERVICE",
    # A unit whose environment names a service, and code that looks a
    # deployed unit up by name (a dev tool forwarding a port to its pods).
    "CONNECTS_TO",
    # Code that reads a configuration key the deployment sets.
    "READS_CONFIG",
    # Code that reads a Kubernetes annotation or label another program sets.
    "READS_METADATA",
    # Code (or a field a decoder fills) reading an environment variable.
    "READS_ENV",
    # Code that reacts to a typed error code (err.code === Codes.X).
    "CATCHES",
    # A type's users, implementations and subclasses change with it.
    "USES_TYPE",
    "IMPLEMENTS",
    "INHERITS_FROM",
    # A field's readers and writers change with its declared type, and a
    # module-level value's with the value.
    "READS_FIELD",
    "WRITES_FIELD",
    "READS_VALUE",
    "WRITES_VALUE",
    # Code using an external package's symbols (a library replaced).
    "USES_PACKAGE",
)
# Nodes that are not code: never entry points, listed as crossed.
_NOT_CODE = (
    "(n:Contract OR n:Component OR n:ConfigKey OR n:EnvironmentVariable "
    "OR n:ExternalPackage OR n:MetadataKey)"
)
# From the changed side to what then depends on it: a handler's route, a
# publisher's destination, a writer's table or column.
FORWARD = (
    "HANDLES",
    "PUBLISHES",
    "WRITES",
    "WRITES_COLUMN",
    "RAISES",
    "SETS_METADATA",
)
# Contracts whose handler is an API entry point.
_API = ("HttpRoute", "GrpcMethod", "GraphqlField", "JsonRpcMethod")
_UI_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte")
_PLACE = re.compile(r"(?P<file>[^:]+):(?P<line>[1-9][0-9]*)")
# Entry point roles, in the order they are listed. ``interface``: a method an
# interface declares, that nothing in the graph calls (its implementations
# run through it). ``managed``: an uncalled method of a class that a
# framework, a container or an interface's caller can run: the class carries
# decorators or names a base type.
KINDS = (
    "api",
    "consumer",
    "receives_value",
    "run",
    "interface",
    "managed",
    "main",
    "ui",
    "module",
    "uncalled",
    "test",
)
# Roles grouped by the class (or file) holding the entry point; the others
# by component.
_BY_OWNER = ("api", "consumer", "receives_value", "run", "interface", "managed")
# A declaration header's decorators or annotations (``@injectable()``), and
# its named base types: the text the parser stored for the declaration.
_DECORATOR = re.compile(r"^\s*@([A-Za-z_][\w.]*)", re.MULTILINE)
_HERITAGE = re.compile(r"\b(?:extends|implements)\b")

# A caller of a reached declaration that passes it a function literal runs
# what the literal calls under it (``lock.using(k, async () => job.run())``):
# an interface method called there reaches each implementation it
# dispatches to, the jobs that run inside the lock.
RUNS = "RUNS"
# The other code using what a reached wrapper keeps of the method it wraps
# (a cache it stores the result in): its readers change with what is kept
# there (the code clearing the cache). They are where the walk ends.
KEEPS = "KEEPS"
# A reached declaration that writes a table or column through a function
# it calls (a data-access helper: InsertUsage(ctx, conn, records...)):
# what it writes changes with it, so the table's readers depend on it.
WRITES_VIA = "WRITES_VIA"
# A publisher on a channel that lives on a reached datastore: down with it.
PUBLISHES_ON = "PUBLISHES_ON"
# The other methods of a class that subscribes to a destination: what it
# receives reaches their callers through them (a listener registry's
# listen and on-message methods), so they depend on the subscription. A
# method that only branches on a message it is handed (a wire value's
# consumer, ``wire_values``) holds no subscription its class hands out.
DELIVERS = "DELIVERS"
# The protocol of wire-value message destinations (``wire_values.PROTOCOL``).
WIRE_VALUE_PROTOCOL = "wire-value"
# Forward value flow. When a value changes (the subject is a variable, a
# configuration key, a field, a column or a table, or the change writes or
# sets one), its readers are not the end: a reader passes what it derives
# from the value on, as arguments of its calls (``value_from`` on CALLS:
# where each argument's value comes from) and in the requests it sends. The
# callee receives the value (PASSES_VALUE), a request carrying it reaches
# its contract (SENDS_VALUE) and the contract's handlers receive it
# (RECEIVES_VALUE); from there it goes on the same way, and into what they
# write. A declaration that receives the value changes with it, not its
# other callers.
VALUE_READS = (
    "READS_ENV",
    "READS_CONFIG",
    "READS_COLUMN",
    "READS_FIELD",
    "READS_VALUE",
    "READS",
)
# A reader of a changed value that stores it in a field, on a line where it
# reads it: the field holds the changed value, and its readers read it.
STORES_VALUE = "STORES_VALUE"
# A generated protobuf accessor's message field in other generated code.
SAME_FIELD = "SAME_FIELD"
# One datum in two fields: a field whose value a write copies into the
# changed field (COPIED_FROM: dto.Name = row.Name reaches row.Name from
# dto.Name), and a field the changed field's value is copied into
# (COPIED_TO). The fields' readers read the datum too; a field the walk
# reaches this way passes it on only to its readers and copies, the same
# way round: from a copy's source, not to the source's other copies.
COPIED_FROM = "COPIED_FROM"
COPIED_TO = "COPIED_TO"
VALUE_CHANGES = ("WRITES", "WRITES_COLUMN", "SETS_ENV", "SETS_CONFIG", STORES_VALUE)
PASSES_VALUE = "PASSES_VALUE"
# A callee that stores the value into an object its caller handed it (a
# field of a parameter, ``*out = v``): the caller holds the value in that
# object from the call on, and so do its own callers when the object was
# theirs.
FILLS_VALUE = "FILLS_VALUE"
SENDS_VALUE = "SENDS_VALUE"
RECEIVES_VALUE = "RECEIVES_VALUE"
# A handler that holds the value answers its contract with it
# (RESPONDS_VALUE), and the contract's clients get it back in the response
# (RECEIVES_RESPONSE) on the line of their request.
RESPONDS_VALUE = "RESPONDS_VALUE"
RECEIVES_RESPONSE = "RECEIVES_RESPONSE"
VALUE_HOPS = (
    PASSES_VALUE,
    SENDS_VALUE,
    RECEIVES_VALUE,
    RESPONDS_VALUE,
    RECEIVES_RESPONSE,
)
# Hops after which a declaration has the value (an entry role
# receives_value when it passes nothing on).
_RECEIVED = (PASSES_VALUE, RECEIVES_VALUE, RECEIVES_RESPONSE)
# What a declaration that receives the value still leads to: what it writes,
# publishes or sets (and the fields it stores the value in).
_VALUE_ONWARD = ("WRITES", "WRITES_COLUMN", "PUBLISHES", "SETS_ENV")
# Hops by which code holding the value hands it out of the process: a reply
# to its contract's clients, a request to another contract, a message, a
# row of another table.
_OUTLETS = (RESPONDS_VALUE, SENDS_VALUE, "PUBLISHES", "WRITES", "WRITES_COLUMN")
_VALUE_READ_LINES = (
    "UNWIND $pairs AS x "
    "MATCH (t) WHERE elementId(t) = x.id "
    "MATCH (v) WHERE elementId(v) = x.value "
    "MATCH (t)-[r]->(v) WHERE type(r) IN $reads AND r.line IS NOT NULL "
    "UNWIND coalesce(r.lines, [r.line]) AS line "
    "RETURN x.id AS id, collect(DISTINCT line) AS lines"
)
_RETURN_SOURCES = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "RETURN id, n.return_sources AS returns"
)


async def _returning(tx, callees, carriers, received):
    """The ``callees`` that return the value: one of their return
    statements takes it from a line they hold it on (``carriers``) or a
    parameter they receive it in (``received``), by ``return_sources``;
    all of them where the parser recorded none."""
    if not callees:
        return set()
    found = set()
    for row in await _rows(tx, _RETURN_SOURCES, ids=sorted(callees)):
        node = row["id"]
        if row["returns"] is None or any(
            _carries(entry, carriers.get(node, set()), received.get(node, set()))
            for entry in row["returns"]
        ):
            found.add(node)
    return found


_PARAMETER_LINES = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "AND (n.parameter_lines IS NOT NULL OR n.parameter_part_lines IS NOT NULL) "
    "RETURN id, n.parameter_lines AS used, n.parameter_part_lines AS parts"
)
_VALUE_OUT = (
    "UNWIND $ids AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (t)-[r:CALLS|HAS_UNRESOLVED_CALL]->(d) WHERE r.value_from IS NOT NULL "
    "RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (t)-[r:REQUESTS]->(d) RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (t)-[r:DISPATCHES_TO]->(d) RETURN d, r, type(r) AS kind "
    # A callback member of a parameter's type (callbacks.onUpdate) runs the
    # function a caller passes for it in an object literal ({ onUpdate }):
    # the caller names both on one line, the function under the member's
    # name.
    "UNION WITH t "
    "MATCH (c)-[k:REFERENCES_FUNCTION]->(t) "
    "MATCH (c)-[r:REFERENCES_FUNCTION]->(d) "
    "WHERE r.line = k.line AND d <> t AND NOT (d)-[:CONTAINS]->(t) "
    "AND (d.name ENDS WITH '.' + last(split(t.name, '.')) "
    "OR d.name = last(split(t.name, '.'))) "
    "RETURN d, r, 'DISPATCHES_TO' AS kind "
    "UNION WITH t "
    "MATCH (t)-[r:WRITES_FIELD]->(d) RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (d)-[r:HANDLES]->(t) RETURN d, r, type(r) AS kind "
    "UNION WITH t "
    "MATCH (t)-[r:HANDLES]->(d) RETURN d, r, 'SERVES' AS kind "
    # A function registered for a route within the registering call (a
    # function literal handed to ``router.get``, ``http.HandleFunc``, on
    # any line of the call): the module registering it HANDLES the route,
    # the function serves it.
    "UNION WITH t "
    "MATCH (m)-[f:REFERENCES_FUNCTION]->(t) "
    "MATCH (m)-[r:HANDLES]->(d) "
    "WHERE r.line <= f.line <= coalesce(r.end_line, r.line) "
    "RETURN d, r, 'SERVES' AS kind "
    "UNION WITH t "
    "MATCH (d)-[r:REQUESTS]->(t) RETURN d, r, 'REQUESTED_BY' AS kind "
    # The same protobuf message field in other generated code: the Go
    # field (named go_name in the Go type generated from the message) and
    # the other accessors generated from it.
    "UNION WITH t "
    "MATCH (t)-[:GENERATED_FROM]->(p:ProtoField)<-[r:GENERATED_FROM]-(d) "
    "WHERE d <> t RETURN d, r, '" + SAME_FIELD + "' AS kind "
    "UNION WITH t "
    "MATCH (t)-[:GENERATED_FROM]->(p:ProtoField)<-[:HAS_FIELD]-(:ProtoMessage)"
    "<-[r:GENERATED_FROM]-(s:Symbol)-[:CONTAINS]->(d:Field) "
    "WHERE d.name = s.name + '.' + p.go_name "
    "RETURN d, r, '" + SAME_FIELD + "' AS kind "
    # From a Go field of a generated message, the accessors other
    # languages' code generated from the same protobuf field.
    "UNION WITH t "
    "MATCH (t:Field)<-[:CONTAINS]-(s:Symbol)-[:GENERATED_FROM]->(:ProtoMessage)"
    "-[:HAS_FIELD]->(p:ProtoField)<-[r:GENERATED_FROM]-(d) "
    "WHERE t.name = s.name + '.' + p.go_name AND d <> t "
    "RETURN d, r, '" + SAME_FIELD + "' AS kind } "
    "WITH t, d, r, kind "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, elementId(d) AS dependent, kind, "
    "r.line AS line, r.value_from AS value_from, r.evidence_type AS evidence, "
    "r.receiver_from AS receiver_from, t.return_sources AS returns, "
    "t.field_store_lines AS stores, t.field_store_sources AS store_sources, "
    "r.column AS column, r.lines AS lines, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: " + _NOT_CODE.replace("n:", "d:") + ", "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]} AS node "
    "ORDER BY target, node.qualified_name, kind, line"
)
_STEP = (
    "UNWIND $frontier AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (d)-[r:" + "|".join(BACKWARD) + "]->(t) "
    "RETURN d, r, type(r) AS kind, true AS up "
    "UNION WITH t "
    "MATCH (t)-[r:"
    + "|".join(FORWARD)
    + "]->(d) RETURN d, r, type(r) AS kind, false AS up "
    "UNION WITH t "
    "MATCH (t)-[:CALLS]->(w)-[r:WRITES|WRITES_COLUMN]->(d) "
    "WHERE NOT (t)-[:WRITES|WRITES_COLUMN]->(d) "
    "RETURN d, r, '" + WRITES_VIA + "' AS kind, false AS up "
    "UNION WITH t "
    "MATCH (d:Field)-[r:COPIES_FIELD]->(t) RETURN d, r, '"
    + COPIED_FROM
    + "' AS kind, false AS up "
    "UNION WITH t "
    "MATCH (t)-[r:COPIES_FIELD]->(d:Field) RETURN d, r, '"
    + COPIED_TO
    + "' AS kind, false AS up "
    "UNION WITH t "
    "MATCH (t:Symbol)-[r:SETS_ENV]->(d) RETURN d, r, type(r) AS kind, false AS up "
    "UNION WITH t "
    "MATCH (t:Datastore)<-[:ON_DATASTORE]-(:MessageDestination)<-[r:PUBLISHES]-(d) "
    "RETURN d, r, '" + PUBLISHES_ON + "' AS kind, false AS up "
    "UNION WITH t "
    "MATCH (t)-[:CONSUMES]->(m:MessageDestination) "
    "WHERE coalesce(m.protocol, '') <> '" + WIRE_VALUE_PROTOCOL + "' "
    "MATCH (o:Symbol)-[:CONTAINS]->(t) WHERE o:Class OR o:Struct "
    "MATCH (o)-[:CONTAINS]->(d:Method) WHERE d <> t "
    "RETURN d, null AS r, '" + DELIVERS + "' AS kind, false AS up "
    "UNION WITH t "
    # The call sites of the target first, then only the calls that say
    # they run there: a target with many callers has many more calls
    # beside them.
    "MATCH (c)-[k:CALLS]->(t) "
    "WITH t, c, collect(toString(k.line) + ':' + toString(k.column)) AS sites "
    # The calls may be in a function literal the caller holds as a value
    # (``syntax.function_literal``), or in one held by that literal.
    "MATCH p = (c)-[:REFERENCES_FUNCTION*0..8]->(h) "
    "WHERE all(x IN relationships(p) WHERE x.rule_id = $literal_rule) "
    "MATCH (h)-[r:CALLS]->(i) "
    "WHERE r.runs_in IS NOT NULL AND any(site IN r.runs_in WHERE site IN sites) "
    "MATCH (i)-[:DISPATCHES_TO]->(d) "
    "RETURN d, r, '" + RUNS + "' AS kind, false AS up } "
    "WITH t, d, r, kind, up "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, elementId(d) AS dependent, kind AS type, "
    "up AS backward, "
    "r.line AS line, r.evidence_type AS evidence, r.caught AS caught, "
    "r.catch_handling AS handling, r.result_use AS result_use, "
    "r.returned AS returned, r.name AS call_name, r.dispatch AS dispatch, "
    "r.scope AS scope, r.value_lines AS value_lines, "
    "r.argument_from AS argument_from, r.sent_through AS sent_through, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: " + _NOT_CODE.replace("n:", "d:") + ", "
    "contract_kind: [l IN labels(d) WHERE l IN $contract_kinds][0]} AS node "
    "ORDER BY target, node.qualified_name, type, line"
)
# Contract hops whose edge can say which calls of the function holding the
# site give the endpoint (``argument_from``: "file:line" of each call): a
# request or consume site in a shared helper whose address or topic comes
# from its callers' arguments.
_FOLDED_HOPS = ("REQUESTS", "CONSUMES")


def _folded_sites(batch, depth):
    """{dependent: the calls ("file:line") that give the endpoint it is
    reached through, or None when one of its sites gives it itself or the
    edge starts at the function making those calls} for the
    dependents ``batch`` reaches first through a ``_FOLDED_HOPS`` hop."""
    found = {}
    for row in batch:
        dependent = row["dependent"]
        if row["type"] not in _FOLDED_HOPS or dependent in depth:
            continue
        calls = row.get("argument_from")
        if not calls or row.get("sent_through"):
            # An edge the index already starts at the function making those
            # calls (``sent_through`` names the helper): every caller of
            # that function sends the request.
            found[dependent] = None
        elif found.get(dependent, ()) is not None:
            found[dependent] = set(found.get(dependent, ())) | set(calls)
    return found


# The helpers between the listed calls and the site: what the function
# a listed call calls reaches the site's function through (a client
# method calls doFetch, doFetch calls doFetchWithResponse, which sends).
_FOLDED_VIA = (
    "UNWIND $pairs AS x "
    "MATCH (t) WHERE elementId(t) = x.t "
    "MATCH (c)-[:CALLS]->(t) "
    "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "AND EXISTS { "
    "MATCH (f)-[k:CALLS]->(called) "
    "WHERE f.repo_url = $repo_url AND f.snapshot_id = $snapshot_id "
    "AND [coalesce(f.file_path, f.path), k.line] IN x.sites "
    "MATCH (called)-[:CALLS*0..3]->(c) } "
    "RETURN DISTINCT x.t AS id, elementId(c) AS via"
)


async def _folded_via(tx, entered, repo_url, snapshot_id):
    """{helper id: (the calls giving its endpoint, the callers that pass
    them on to it)} for ``entered`` (``_folded_sites``)."""
    pairs = []
    for target, calls in entered.items():
        if not calls:
            continue
        sites = []
        for call in sorted(calls):
            file, _, line = call.rpartition(":")
            if file and line.isdigit():
                sites.append([file, int(line)])
        pairs.append({"t": target, "sites": sites})
    if not pairs:
        return {}
    via = defaultdict(set)
    for row in await _rows(
        tx, _FOLDED_VIA, pairs=pairs, repo_url=repo_url, snapshot_id=snapshot_id
    ):
        via[row["id"]].add(row["via"])
    return {
        target: (frozenset(calls), frozenset(via.get(target, ())))
        for target, calls in entered.items()
        if calls
    }


def _from_folded_call(row, folded):
    """Whether a CALLS row into a helper reached through endpoints its
    callers' arguments give (``folded``) is one of those calls, or a call
    from a helper passing them on: the helper's other callers send to
    other endpoints."""
    given = folded.get(row["target"])
    if given is None or row["type"] != "CALLS":
        return True
    sites, via = given
    if row["dependent"] in via:
        return True
    file = row["node"].get("file")
    return isinstance(row["line"], int) and f"{file}:{row['line']}" in sites


# Code reached because it calls or reads the changed code: what it
# publishes changes with it only where the change reaches the publish (a
# publish on a line the code calls or reads it on, an argument whose value
# comes from such a line, or the declaration publishing as a whole: a
# thunk, a handler whose result is the message). Its other publishes send
# what they sent before.
_DEPENDS_ON = (
    "CALLS",
    "DISPATCHES_TO",
    "REFERENCES_FUNCTION",
    "READS",
    "READS_FIELD",
    "READS_VALUE",
    "READS_COLUMN",
    "READS_CONFIG",
    "READS_ENV",
)
_PUBLISH_SOURCES = (
    "UNWIND $pairs AS x "
    "MATCH (t) WHERE elementId(t) = x.t "
    "MATCH (p) WHERE elementId(p) = x.p "
    "OPTIONAL MATCH (t)-[r]->(p) WHERE type(r) = x.type "
    "WITH t, x, collect(coalesce(r.lines, [r.line])) AS reached "
    "OPTIONAL MATCH (t)-[k:CALLS|HAS_UNRESOLVED_CALL]->() "
    "WHERE k.line IN x.lines AND k.value_from IS NOT NULL "
    "RETURN x.t AS id, reached, collect([k.line, k.value_from]) AS calls"
)


_ALL_LINES = 1 << 30


def _scope(row):
    """(first, last) line of the code handling the message a CONSUMES row
    reaches its consumer through, None for any other row."""
    scope = row.get("scope")
    if row["type"] != "CONSUMES" or not scope or len(scope) != 2:
        return None
    return (scope[0], scope[1])


async def _publish_sources(tx, batch, parent, nodes, depth):
    """The PUBLISHES rows of ``batch`` from code reached only as a caller
    or reader of what the walk reached that the change does not reach
    (``_DEPENDS_ON``)."""
    asked = defaultdict(set)
    for row in batch:
        target = row["target"]
        hop = parent.get(target)
        if (
            row["type"] == "PUBLISHES"
            and depth.get(target)
            and hop is not None
            and hop[1] in _DEPENDS_ON
            and isinstance(row["line"], int)
            and row["line"] != nodes[target].get("start_line")
        ):
            asked[target].add(row["line"])
    if not asked:
        return set()
    pairs = [
        {
            "t": target,
            "p": parent[target][0],
            "type": parent[target][1],
            "lines": sorted(lines),
        }
        for target, lines in asked.items()
    ]
    reaches = {}
    for row in await _rows(tx, _PUBLISH_SOURCES, pairs=pairs):
        lines = {
            line
            for found in row["reached"]
            for line in found or ()
            if isinstance(line, int)
        }
        if parent[row["id"]][2] is not None:
            lines.add(parent[row["id"]][2])
        reaches[row["id"]] = (
            lines,
            {
                line
                for line, value_from in row["calls"]
                if line is not None and _from_lines(value_from, lines)
            },
        )
    unrelated = set()
    for row in batch:
        target = row["target"]
        if row["type"] != "PUBLISHES" or row["line"] not in asked.get(target, ()):
            continue
        lines, carried = reaches.get(target, (set(), set()))
        if not lines:
            continue
        scope = row.get("scope")
        if row["line"] in lines or row["line"] in carried:
            continue
        if lines.intersection(row.get("value_lines") or ()):
            # A line whose value the message carries (a thunk's result).
            continue
        if (
            scope
            and len(scope) == 2
            and any(scope[0] <= line <= scope[1] for line in lines)
        ):
            # The code whose result the publish sends (a thunk's payload
            # creator) is where the change is reached.
            continue
        unrelated.add(id(row))
    return unrelated


# Dependents the walk reached before only say whether a target nothing
# new calls is called, and by code in which files (a test's, or code that
# runs in another process): one per file and kind is enough.
_CALLED_BY_SEEN = (
    "UNWIND $frontier AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "MATCH (d)-[r:" + "|".join(BACKWARD) + "]->(t) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "WITH t, type(r) AS type, coalesce(d.file_path, d.path) AS file, "
    "collect(elementId(d)) AS dependents "
    "RETURN elementId(t) AS target, dependents, type, file"
)


def _called_by_seen(rows, seen):
    """``_CALLED_BY_SEEN`` rows kept to dependents the walk reached before
    (``seen``): one per target, file and kind, ordered so."""
    out = []
    for r in rows:
        dependent = next((d for d in r["dependents"] if d in seen), None)
        if dependent is None:
            continue
        out.append(
            {
                "target": r["target"],
                "dependent": dependent,
                "type": r["type"],
                "line": None,
                "evidence": None,
                "caught": None,
                "node": {"file": r["file"]},
            }
        )
    out.sort(key=lambda r: (r["target"], r["node"]["file"] or "", r["type"]))
    return out


_NODE = (
    "{.qualified_name, .name, .kind, file: coalesce(s.file_path, s.path), "
    ".start_line, file_node: s:File, contract: " + _NOT_CODE.replace("n:", "s:") + ", "
    "contract_kind: [l IN labels(s) WHERE l IN $contract_kinds][0]}"
)
_CONTRACT_KINDS = [
    "Datastore",
    "DbColumn",
    "DbTable",
    "GraphqlField",
    "GrpcMethod",
    "JsonRpcMethod",
    "HttpRoute",
    "MessageDestination",
    "ErrorCode",
    "Component",
    "ConfigKey",
    "EnvironmentVariable",
    "ExternalPackage",
    "MetadataKey",
]


# Calls that run a function the call does not name: the call graph tools'
# targets of a call through a field, parameter or variable holding it.
_VALUE_DISPATCHES = ("vta", "points-to", "parameter")
_CALL_HOPS = ("CALLS", "DISPATCHES_TO", "REFERENCES_FUNCTION")


async def _naming(tx, running, through_value):
    """The code of ``running`` that names the function it runs through a
    value, or an interface method dispatching to it, as a value itself."""
    if not running:
        return []
    rows = await _rows(
        tx,
        "UNWIND $pairs AS x MATCH (d) WHERE elementId(d) = x.d "
        "MATCH (f) WHERE elementId(f) = x.f "
        "AND (EXISTS { (d)-[:REFERENCES_FUNCTION]->(f) } "
        "OR EXISTS { (d)-[:REFERENCES_FUNCTION]->(:Symbol)-[:DISPATCHES_TO]->(f) }) "
        "RETURN DISTINCT x.d AS id",
        pairs=[{"d": node, "f": through_value[node]} for node in running],
    )
    return sorted(row["id"] for row in rows)


async def _calling_passers(tx, running, through_value, passers, stopped):
    """The stopped passers of a function that call code ``running`` it
    through a held value."""
    pairs = [
        {"d": node, "p": sorted(passers[through_value[node]] & stopped)}
        for node in running
        if passers[through_value[node]] & stopped
    ]
    if not pairs:
        return []
    rows = await _rows(
        tx,
        "UNWIND $pairs AS x MATCH (d) WHERE elementId(d) = x.d "
        "MATCH (p)-[:CALLS]->(d) WHERE elementId(p) IN x.p "
        "RETURN DISTINCT elementId(p) AS id",
        pairs=pairs,
    )
    found = sorted({row["id"] for row in rows})
    stopped.difference_update(found)
    return found


def _through_value(row, target):
    """Whether a CALLS row runs ``target`` through a value the caller holds:
    a call graph tool's target whose name the call does not write (``h.Fn()``
    running ``patchChannel``). A method a call of its own name reaches (an
    interface method's implementation) is called by name."""
    if row["type"] != "CALLS" or row.get("dispatch") not in _VALUE_DISPATCHES:
        return False
    called = row.get("call_name")
    name = (target.get("name") or "").rpartition(".")[2]
    return bool(called) and bool(name) and called != name


def _short(node):
    """``Name (file:line)``; a file's top level is ``file (top level)``; a
    contract is its name."""
    if node.get("contract"):
        return f"{node.get('contract_kind') or 'Contract'} {node.get('name')}"
    if node.get("file_node"):
        return f"{node.get('file')} (top level)"
    place = node.get("file") or "?"
    if node.get("start_line") is not None:
        place += f":{node['start_line']}"
    return f"{node.get('name') or node.get('qualified_name')} ({place})"


def _hop_name(node):
    if node.get("contract"):
        return f"[{node.get('contract_kind') or 'Contract'} {node.get('name')}]"
    if node.get("file_node"):
        return f"{PurePosixPath(node.get('file') or '?').name} (top level)"
    return node.get("name") or node.get("qualified_name") or "?"


def _is_test(path):
    return "test" in source_roles(path)


# How long a read the database timed out may take on its second try: the
# first reads after a start run on a cold page cache, and the widest walks
# of a large repository take minutes.
SLOW_READ_TIMEOUT = 300


async def blast_radius(
    service, subject, repo_url, *, snapshot_id, timeout=30, **options
):
    """``_blast_radius`` (what depends on ``subject``), read a second time
    under ``SLOW_READ_TIMEOUT`` when the database timed the first read out,
    both within the call's time (``call_budget``)."""
    # A table as the planner and this answer print it (``table comment``,
    # ``dbtable users``) is the table's name.
    found = re.fullmatch(r"\s*(?:db)?table\s+(\S+)\s*", str(subject or ""), re.IGNORECASE)
    if found:
        subject = found.group(1)
    with call_budget.started(), _snapshot_reads(service, repo_url, snapshot_id):
        try:
            return await _blast_radius(
                service,
                subject,
                repo_url,
                snapshot_id=snapshot_id,
                timeout=call_budget.limit(timeout),
                **options,
            )
        except Exception as error:
            if not timed_out(error) or timeout >= SLOW_READ_TIMEOUT:
                raise
        return await _blast_radius(
            service,
            subject,
            repo_url,
            snapshot_id=snapshot_id,
            timeout=call_budget.limit(SLOW_READ_TIMEOUT),
            **options,
        )


async def _blast_radius(
    service,
    subject,
    repo_url,
    *,
    snapshot_id,
    max_depth=30,
    max_nodes=20000,
    max_entries=25,
    exclude_tests=False,
    max_groups=12,
    group=None,
    offset=0,
    timeout=30,
    view="places",
    failure=None,
    guard=None,
    trace=None,
):
    """What depends on ``subject``, transitively, grouped by entry point.

    ``subject`` is a qualified name, a place (``file:line``: the declaration
    there), a file path (every declaration in it), a contract's qualified
    name or name (``GET /api/x``, a gRPC method, a table, the ``redis``
    datastore) or a deployment unit's qualified name (a Kubernetes Service:
    the code whose datastore client the deployment points at it, through
    the configuration key or environment variable it is built from).
    Returns counts by
    depth, by entry point role and by component; the groups of entry points
    (role and the class, file or component holding them), each with its
    count and examples with their chains to the change (``max_entries`` in
    all, at least one per group shown while they last); and ``completeness``.

    ``group`` (an id from ``groups`` or ``by_component``) lists that group's
    entry points instead, ``max_entries`` from ``offset``.

    ``view="places"`` (the default) answers in the shared answer format
    instead (``_places``): one line per place the change reaches, grouped by
    component, saying how the change reaches it and what happens there; the
    code that only passes it on is counted. ``failure`` walks as a failure
    of the subject: a call whose caller handles the error and carries on (a
    fallback, a log, an empty result) stops it there, and what lies behind
    is counted, not listed. By default a datastore, a message destination
    or a deployed service is walked as a failure, other subjects as a
    change.

    ``view="groups"`` folds the reach into groups by each place's nearest
    shared point (``impact_groups``): a contract kind, an interface type, a
    shared step two or more of this change's callers go through, or the
    change itself, split by role, component, link kind and direct or
    further. The planner works with these groups.

    ``guard`` (a declaration, as ``subject`` names one, or a list of them:
    an access, tenancy or feature check) walks only the paths that pass
    none of them: a
    declaration that calls the guard (directly, through an interface that
    dispatches to it, or through a check wrapper: a caller of the guard
    that the walk from the subject does not reach) is not walked past.
    What is still reached reaches the subject without the check; the
    answer's ``guard`` counts the guarded declarations met. The order of
    calls inside a declaration is not read: one that calls the guard
    anywhere guards everything it calls. A guarded answer's ``goes_out``
    says where the data goes once read (``_goes_out``): the ways the code
    holding it hands it out, whether the check is on the way or not.

    ``trace`` (a dict) gets the walk itself: ``nodes`` (each reached node
    by its element id), ``parent`` (each node's first hop back towards the
    subject: the node, the edge type, its line and evidence), ``root`` and
    ``seeds``, for a caller that draws the walk rather than the answer.
    """
    if view not in ("places", "entry_points", "groups"):
        raise ValueError("view must be places, entry_points or groups")
    if failure is not None and type(failure) is not bool:
        raise ValueError("failure must be true or false")
    if type(max_depth) is not int or not 1 <= max_depth <= 30:
        raise ValueError("max_depth must be an integer from 1 to 30")
    if type(max_nodes) is not int or not 1 <= max_nodes <= 100_000:
        raise ValueError("max_nodes must be an integer from 1 to 100000")
    if type(max_entries) is not int or not 0 <= max_entries <= 200:
        raise ValueError("max_entries must be an integer from 0 to 200")
    if type(max_groups) is not int or not 1 <= max_groups <= 200:
        raise ValueError("max_groups must be an integer from 1 to 200")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if group is not None and (not isinstance(group, str) or not group):
        raise ValueError("group must be a group id from an earlier answer")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("subject must be a nonempty string")
    if isinstance(guard, str):
        guard = [guard]
    if guard is not None and (
        not isinstance(guard, (list, tuple))
        or not guard
        or not all(isinstance(g, str) and g.strip() for g in guard)
    ):
        raise ValueError("guard must be a nonempty string or list of strings")
    if _PLACE.fullmatch(subject):
        subject = await service._anchor(subject, repo_url, snapshot_id, 5)
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        # Relationship types a snapshot has none of (CONSUMES in a repository
        # without queues) are expected, not mistakes.
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            stops = None
            if guard is not None:
                guard = [
                    (
                        await service._anchor(g, repo_url, snapshot_id, 5)
                        if _PLACE.fullmatch(g)
                        else g
                    )
                    for g in guard
                ]
                stops = await _guard_stops(
                    tx,
                    guard,
                    subject,
                    repo_url,
                    snapshot_id,
                    max_depth,
                    max_nodes,
                    exclude_tests,
                    failure,
                )
            trace = {} if trace is None else trace
            answer = await _walk(
                tx,
                subject,
                repo_url,
                snapshot_id,
                max_depth,
                max_nodes,
                max_entries,
                exclude_tests,
                max_groups,
                group,
                offset,
                view,
                failure,
                stops,
                trace=trace,
            )
            if group is None:
                await _text_search(
                    service, tx, answer, trace, exclude_tests, repo_url, snapshot_id
                )
            if stops is not None and group is None:
                # Where the data goes once read, checked or not: the walk
                # from the subject that does not stop at the guard.
                out = {}
                await _walk(
                    tx,
                    subject,
                    repo_url,
                    snapshot_id,
                    max_depth,
                    max_nodes,
                    0,
                    exclude_tests,
                    1,
                    None,
                    0,
                    "entry_points",
                    False,
                    None,
                    reached_only=True,
                    trace=out,
                )
                answer["goes_out"] = await _goes_out(
                    tx, stops, out, trace, exclude_tests, repo_url, snapshot_id
                )
            return answer
        finally:
            await tx.rollback()


async def group_members(
    service, subject, repo_url, *, snapshot_id, max_depth=30, timeout=60
):
    """Each place ``subject`` reaches within ``max_depth`` hops, by graph
    id, with the impact group it falls in (``view="groups"``):
    ``{id: {key, label, depth}}``. The planner lists and decides a plan's
    places by these groups."""
    with _snapshot_reads(service, repo_url, snapshot_id):
        return await _group_members(
            service, subject, repo_url, snapshot_id, max_depth, timeout
        )


async def _group_members(service, subject, repo_url, snapshot_id, max_depth, timeout):
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            await service._marker(tx, repo_url, snapshot_id)
            trace = {}
            await _walk(
                tx,
                subject,
                repo_url,
                snapshot_id,
                max_depth,
                20000,
                0,
                False,
                1,
                None,
                0,
                "groups",
                trace=trace,
            )
            return trace.get("members") or {}
        finally:
            await tx.rollback()


# Contracts code names by a string it writes out whole: a text search for
# that string finds their uses.
_TEXT_CONTRACTS = ("EnvironmentVariable", "MessageDestination")


async def _text_search(service, tx, answer, trace, exclude, repo_url, snapshot_id):
    """Whether a text search for the subject's name would find more than
    the answer: every line of the analyzed files naming a declaration
    subject is accounted for (a link from a place the walk reached, the
    declaration, an import, a comment, a string, another declaration of the
    name, a call no resolver linked and why, a test the answer leaves out)
    and what is left is named. Said in ``text_search``; when nothing is
    left, ``completeness`` says a text search adds nothing. Needs the
    service's workspace (the files as analyzed); it only adds to an answer
    and never fails it."""
    root = trace.get("root") or {}
    named = root.get("contract_kind") in _TEXT_CONTRACTS
    if (
        getattr(service, "workspace", None) is None
        or not isinstance(answer, dict)
        or (root.get("contract") and not named)
        or root.get("file_node")
        or not root.get("name")
    ):
        return
    # A declaration by the last part of its name; a variable or a message
    # destination by its whole name, as code writes it in a string.
    name = root["name"] if named else root["name"].rsplit(".", 1)[-1]
    ids = {
        id
        for id, node in trace["seeds"].items()
        if node is root or node.get("qualified_name") == root.get("qualified_name")
    }
    try:
        check = await service.account_mentions(
            tx, name, ids, set(trace["nodes"]), repo_url, snapshot_id
        )
    except Exception:  # noqa: BLE001 - an answer never fails for its check
        return
    if not check:
        return
    from .result_text import text_search_sentence

    if exclude and check.get("left_out"):
        # A name too common to account for line by line has no left_out.
        tests = [e for e in check["left_out"] if _is_test(e["file"])]
        check["left_out"] = [e for e in check["left_out"] if e not in tests]
        check["excluded_tests"] = len(tests)
    said, settled = text_search_sentence(check)
    answer["text_search"] = said
    if settled and isinstance(answer.get("completeness"), str):
        answer["completeness"] = (
            answer["completeness"].rstrip(".")
            + f"; a text search for {name} finds nothing more."
        )


async def _rows(tx, query, **parameters):
    memo = _SNAPSHOT_ROWS.get()
    if memo is not None:
        per_node = _per_node(query, parameters)
        if per_node is not None:
            return await _memo_rows(tx, memo, query, parameters, *per_node)
    result = await tx.run(query, parameters)
    return [record.data() async for record in result]


# Rows of a snapshot's graph kept per node while a read that only reads
# the snapshot runs (``check_exits``): ``{(query, other parameters, node):
# rows}``. A walk asks for the same nodes' neighbours again and again (the
# same callers from every check and every level); the snapshot does not
# change, so each node is read once.
_SNAPSHOT_ROWS = contextvars.ContextVar("snapshot_rows", default=None)
_ROWS_KEPT = 400000
_PER_NODE = {}
_UNWOUND = re.compile(r"^\s*UNWIND \$(frontier|ids) AS id\b")


def _per_node(query, parameters):
    """``(parameter, other parameters key, form)`` when ``query`` answers
    each node of its list parameter on its own (``_node_form``), else
    None."""
    found = _UNWOUND.match(query)
    if not found or not isinstance(parameters.get(found.group(1)), list):
        return None
    name = found.group(1)
    if query not in _PER_NODE:
        _PER_NODE[query] = _node_form(query)
    form = _PER_NODE[query]
    if form is None:
        return None
    try:
        others = json.dumps(
            {k: v for k, v in parameters.items() if k != name},
            sort_keys=True,
            default=str,
        )
    except (TypeError, ValueError):
        return None
    return name, others, form


_CLAUSE = re.compile(
    r"\b(OPTIONAL MATCH|MATCH|WHERE|RETURN|UNWIND|CALL|WITH|ORDER BY|LIMIT|SKIP|"
    r"UNION)\b"
)


def _node_form(query):
    """How to read ``query`` node by node, or None. It must unwind its
    list as ``id`` and combine no rows across nodes outside its subqueries:
    no aggregation, limit, skip or union, no ``WITH DISTINCT`` dropping
    ``id``, one ``RETURN``. Each ``WITH`` outside a subquery is given
    ``id`` too, and the ``RETURN`` gives it as ``__node``. A final
    ``ORDER BY`` on returned columns (``alias`` or ``alias.key``, rising)
    is done after the nodes' rows are put together: ``{"query", "distinct",
    "order"}``."""
    # Clauses outside subqueries, with where each starts.
    clauses, depth, quote = [], 0, None
    for i, ch in enumerate(query):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            m = _CLAUSE.match(query, i)
            if m and (i == 0 or not (query[i - 1].isalnum() or query[i - 1] == "_")):
                clauses.append((i, m.group(1)))
    kinds = [k for _, k in clauses]
    if kinds.count("RETURN") != 1 or {"LIMIT", "SKIP", "UNION"} & set(kinds):
        return None
    # The node each listed id names: rows grouped by it are one node's.
    bound = re.search(r"MATCH \((\w+)\) WHERE elementId\(\1\) = id\b", query)
    own = {"id"} | ({bound.group(1)} if bound else set())
    ends = [i for i, _ in clauses[1:]] + [len(query)]
    out, last, order = [], 0, None
    for (start, kind), end in zip(clauses, ends):
        text = query[start:end]
        if kind in ("WITH", "RETURN") and _AGGREGATE.search(text):
            # Rows combined per the node are still that node's alone.
            items = _items(re.sub(r"^(WITH|RETURN)\s+(DISTINCT\s+)?", "", text.strip()))
            keys = [x for x in items if not _AGGREGATE.search(x)]
            if not any(_names_own(k, own) for k in keys):
                return None
        if kind == "WITH":
            items = re.sub(r"^WITH\s+(DISTINCT\s+)?", "", text.strip())
            kept = any(x.strip() in ("*", "id") for x in _items(items))
            if not kept:
                if re.match(r"WITH\s+DISTINCT\b", text):
                    return None
                out.append(query[last:start] + "WITH id, " + query[start + 4 : end])
                last = end
        elif kind == "RETURN":
            out.append(query[last:end].rstrip() + ", id AS __node ")
            last = end
        elif kind == "ORDER BY":
            order = []
            for key in query[start + 8 : end].split(","):
                m = re.fullmatch(
                    r"\s*([A-Za-z_]\w*)(?:\.([A-Za-z_]\w*))?(\s+ASC)?\s*", key
                )
                if not m:
                    return None
                order.append((m.group(1), m.group(2)))
            last = end
    out.append(query[last:])
    tail = query[clauses[kinds.index("RETURN")][0] :]
    return {
        "query": "".join(out),
        "distinct": bool(re.match(r"RETURN\s+DISTINCT\b", tail)),
        "order": order,
    }


def _names_own(item, own):
    """Whether a projection item is the listed node itself (its variable,
    ``elementId`` or a property of it), so grouping by it groups by node."""
    m = re.fullmatch(
        r"\s*(?:(\w+)|elementId\((\w+)\)|(\w+)\.\w+)(?:\s+AS\s+\w+)?\s*", item
    )
    return bool(m) and (m.group(1) or m.group(2) or m.group(3)) in own


_AGGREGATE = re.compile(
    r"\b(count|collect|sum|avg|min|max|percentile\w*|stDev\w*)\s*\(", re.I
)


def _items(text):
    """The comma-separated items of a projection, commas inside brackets
    kept."""
    out, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


async def _memo_rows(tx, memo, query, parameters, name, others, form):
    asked = parameters[name]
    # Nodes another read is reading now are waited for, not read again.
    missing, waiting = [], {}
    for i in dict.fromkeys(asked):
        held = memo.get((query, others, i))
        if held is None:
            missing.append(i)
        elif isinstance(held, asyncio.Future):
            waiting[i] = held
    if missing:
        loop = asyncio.get_running_loop()
        pending = {i: loop.create_future() for i in missing}
        for i, future in pending.items():
            memo[query, others, i] = future
        try:
            result = await tx.run(form["query"], {**parameters, name: missing})
            got = {i: [] for i in missing}
            async for record in result:
                row = record.data()
                node = row.pop("__node")
                # Kept with the key a distinct read compares, made once.
                key = (
                    json.dumps(row, sort_keys=True, default=str)
                    if form["distinct"]
                    else None
                )
                # And with where it sorts, made once too.
                order = (
                    tuple(_order_key(row, k) for k in form["order"])
                    if form["order"]
                    else None
                )
                got.setdefault(node, []).append((key, order, row))
        except BaseException as error:
            for i, future in pending.items():
                memo.pop((query, others, i), None)
                future.set_exception(error)
                future.exception()  # read here: a waiter may not exist
            raise
        for i, future in pending.items():
            memo[query, others, i] = got.get(i, [])
            future.set_result(got.get(i, []))
        while len(memo) > _ROWS_KEPT:
            memo.pop(next(iter(memo)))
    for i, future in waiting.items():
        await future
    kept, seen = [], set()
    for i in asked:
        held = memo.get((query, others, i))
        rows = held.result() if isinstance(held, asyncio.Future) else held or ()
        for key, order, row in rows:
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            kept.append((order, row))
    if form["order"]:
        kept.sort(key=_first)
    if _FROZEN:
        return [_frozen(row) for _, row in kept]
    return [row for _, row in kept]


def _first(pair):
    return pair[0]


# Kept rows are shared by every read asking for them: callers read them
# and never change them. ``DEEPTHOUGHT_FROZEN_ROWS`` hands out read-only
# copies instead, so a caller changing one fails where it does (tests).
_FROZEN = bool(os.environ.get("DEEPTHOUGHT_FROZEN_ROWS"))


class _FrozenDict(dict):
    def _refuse(self, *args, **kwargs):
        raise TypeError("a kept row is shared: copy it before changing it")

    __setitem__ = __delitem__ = _refuse
    pop = popitem = clear = update = setdefault = _refuse


class _FrozenList(list):
    def _refuse(self, *args, **kwargs):
        raise TypeError("a kept row is shared: copy it before changing it")

    __setitem__ = __delitem__ = __iadd__ = _refuse
    append = extend = insert = pop = remove = clear = sort = reverse = _refuse


def _frozen(value):
    if type(value) is dict:
        return _FrozenDict({k: _frozen(v) for k, v in value.items()})
    if type(value) is list:
        return _FrozenList(_frozen(v) for v in value)
    return value


def _order_key(row, key):
    """A sort key as Cypher orders values rising: nulls last."""
    alias, prop = key
    value = row.get(alias)
    if prop is not None:
        value = value.get(prop) if isinstance(value, dict) else None
    if value is None:
        return (2, "")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value)
    return (1, str(value))


_FILE_NAME = re.compile(r"(?P<file>[^:]+\.[A-Za-z0-9]+):(?P<name>[A-Za-z_$][\w$.]*)")


async def _member_named(tx, scope):
    """A declaration named by its last part (``Run`` for ``Server.Run``) or
    as ``file:Name``: the one outside tests whose name is it or ends with
    ``.`` + it, in that file when one is given. Tests count only when no
    other declaration matches."""
    subject = scope["subject"]
    place = _FILE_NAME.fullmatch(subject)
    file, name = (place["file"], place["name"]) if place else (None, subject)
    if not re.fullmatch(r"[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*", name):
        return []
    rows = await _rows(
        tx,
        "MATCH (s:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE (s.name = $name OR s.name ENDS WITH '.' + $name) "
        "AND s.source_definition_id IS NULL "
        "AND ($file IS NULL OR coalesce(s.file_path, s.path) = $file "
        "OR coalesce(s.file_path, s.path) ENDS WITH '/' + $file) "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node "
        "ORDER BY s.qualified_name LIMIT 50",
        name=name,
        file=file,
        **scope,
    )
    code = [r for r in rows if not _is_test(r["node"].get("file") or "")]
    return code or rows


def _one_declaration(named):
    """The rows when they are one declaration: what a test double (a mock or
    fake of it) or a test declares beside real code is left out, and the
    same name at the same place recorded twice (an interface method as a
    method and as a field) is one. None when several places remain."""
    real = [
        r
        for r in named
        if not _is_test(r["node"].get("file") or "")
        and "mock" not in source_roles(r["node"].get("file") or "")
    ]
    rows = real or named
    places = {(r["node"].get("file"), r["node"].get("start_line")) for r in rows}
    if rows and len(places) == 1 and None not in next(iter(places)):
        return rows
    return None


async def _by_name(tx, scope):
    """The subject's nodes when it is not a qualified name: a service or
    package by its name, its directory or its bare name (``bridge`` for
    ``Deployment/bridge``), all of them together, since a service is its
    package and the units that deploy it; else the one declaration with
    that name. Several declarations, or none, raise with the qualified
    names to pass instead."""
    subject = scope["subject"]
    named = await _rows(
        tx,
        "CALL { MATCH (s:Component {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE $subject IN [s.name, s.display_name, s.root] "
        "OR s.name ENDS WITH '/' + $subject RETURN s "
        "UNION MATCH (s:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "name: $subject}) WHERE s.source_definition_id IS NULL RETURN s } "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node "
        "ORDER BY s.qualified_name LIMIT 50",
        **scope,
    )
    components = [r for r in named if r["node"].get("contract_kind") == "Component"]
    if components:
        return components
    if len(named) == 1:
        return named
    # One declaration that two readers recorded (a class property holding an
    # arrow function, as a method and as a field) beside its test doubles
    # is one subject.
    one = _one_declaration(named)
    if one:
        return one
    if not named and subject.count("::") >= 2:
        # A qualified name whose id part no longer matches (or was copied
        # wrong): the declaration of that name in that file.
        _, path, name = subject.split("::")[:3]
        named = await _member_named(tx, {**scope, "subject": f"{path}:{name}"})
        one = _one_declaration(named)
        if one:
            return one
    if not named:
        # A key as a config file writes it (``regularWorkspace``): the
        # configuration key whose path ends with it.
        named = await _rows(
            tx,
            "MATCH (s:ConfigKey {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
            "WHERE s.name ENDS WITH '.' + toLower($subject) "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node "
            "ORDER BY s.qualified_name LIMIT 20",
            **scope,
        )
        if len(named) == 1:
            return named
        if named:
            raise ValueError(
                f"{len(named)} configuration keys end with {subject}; pass one "
                "as the subject: " + "; ".join(r["node"]["name"] for r in named)
            )
    if not named:
        named = await _member_named(tx, scope)
        one = _one_declaration(named)
        if one:
            return one
        if named:
            raise ValueError(
                f"{len(named)} declarations are named {subject}; pass one's "
                "qualified name as the subject: "
                + "; ".join(_candidate(r["node"]) for r in named[:10])
            )
    if not named:
        tail = re.split(r"[/:.@]", subject.rstrip("/:."))[-1] or subject
        named = await _rows(
            tx,
            "MATCH (s {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
            "WHERE (s:Component OR s:Contract OR s:Symbol) "
            "AND toLower(s.name) CONTAINS toLower($tail) "
            "AND s.source_definition_id IS NULL "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node "
            "ORDER BY s:Component DESC, s:Contract DESC, "
            "size(s.name), s.qualified_name LIMIT 10",
            tail=tail,
            **scope,
        )
        if not named:
            raise ValueError(f"nothing named {subject} in this snapshot")
        raise ValueError(
            f"nothing named {subject} in this snapshot. Similar names, "
            "each a subject to pass as written: "
            + "; ".join(_candidate(r["node"]) for r in named)
        )
    raise ValueError(
        f"{len(named)} declarations are named {subject}; pass one's qualified "
        "name as the subject: " + "; ".join(_candidate(r["node"]) for r in named[:10])
    )


def _candidate(node):
    """A subject to retry with: its qualified name, and where it is."""
    kind = node.get("contract_kind") or node.get("kind") or "symbol"
    where = node.get("file")
    if where and node.get("start_line"):
        where += f":{node['start_line']}"
    return f"{node['qualified_name']} ({kind}" + (f", {where})" if where else ")")


async def _seeds(tx, subject, repo_url, snapshot_id):
    scope = dict(
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        subject=subject,
        contract_kinds=_CONTRACT_KINDS,
    )
    found = await _rows(
        tx,
        # Each kind by its own index or label, not every node of the
        # snapshot.
        "CALL { MATCH (s:GraphNode {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "qualified_name: $subject}) "
        # A file by its qualified name too: the graph names files that way
        # in its answers.
        "WHERE s:Symbol OR s:Contract OR s:Component OR s:ConfigKey "
        "OR s:EnvironmentVariable OR s:MetadataKey OR s:ExternalPackage "
        "OR s:File RETURN s "
        "UNION MATCH (s:Contract {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE s.name = $subject RETURN s "
        # A configuration key is its lowercased key path (json, else yaml
        # tags): its name in a config file, any case, is it too.
        "UNION MATCH (s:ConfigKey {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE s.name IN [$subject, toLower($subject)] RETURN s "
        "UNION MATCH (s:EnvironmentVariable {repo_url: $repo_url, "
        "snapshot_id: $snapshot_id}) WHERE s.name = $subject RETURN s "
        # A Kubernetes key or condition type by a Go constant declared
        # with its value (pkg.Const or Const).
        "UNION MATCH (s:MetadataKey {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE s.name = $subject "
        "OR last(split($subject, '.')) IN coalesce(s.constants, []) RETURN s "
        "UNION MATCH (s:File {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "path: $subject}) RETURN s "
        "UNION MATCH (s:ExternalPackage {repo_url: $repo_url, "
        "snapshot_id: $snapshot_id}) WHERE s.name = $subject RETURN s } "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node "
        "ORDER BY s.qualified_name LIMIT 20",
        **scope,
    )
    if not found:
        found = await _by_name(tx, scope)
    # A service's units (its package and what deploys it) are one subject.
    contracts = [
        row
        for row in found
        if row["node"]["contract"] and row["node"]["contract_kind"] != "Component"
    ]
    # One contract served in several places (a route registered on two
    # routers) is one subject: the same name and kind is the same contract
    # to its clients.
    if (
        len(contracts) > 1
        and len(contracts) == len(found)
        and len({row["node"]["contract_kind"] for row in contracts}) > 1
    ):
        raise ValueError(
            f"several contracts are named {subject}: "
            + ", ".join(sorted(row["node"]["qualified_name"] for row in contracts))
            + "; pass one's qualified name"
        )
    seeds = {row["id"]: row["node"] for row in found}
    # A contract named by its qualified name is still the one contract its
    # other copies of the same kind and name are (a route registered on two
    # routers, a client's and a server's record of one route): its clients
    # link to whichever copy they matched.
    named = sorted(
        {
            (row["node"]["contract_kind"], row["node"]["name"])
            for row in contracts
            if row["node"].get("name")
        }
    )
    if named:
        twins = await _rows(
            tx,
            "UNWIND $named AS pair MATCH (s:Contract {repo_url: $repo_url, "
            "snapshot_id: $snapshot_id}) WHERE s.name = pair[1] "
            "AND pair[0] IN labels(s) "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node",
            named=[list(pair) for pair in named],
            **scope,
        )
        for row in twins:
            seeds.setdefault(row["id"], row["node"])
    # A declaration's members, and a file's declarations, change with it.
    members = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
        "MATCH (s)-[:CONTAINS|DEFINES*1..10]->(m:Symbol) "
        "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
        "AND m.source_definition_id IS NULL "
        "WITH DISTINCT m AS s "
        "RETURN elementId(s) AS id, s " + _NODE + " AS node",
        ids=list(seeds),
        **scope,
    )
    for row in members:
        seeds.setdefault(row["id"], row["node"])
    # A schema file (a .proto, a GraphQL schema, an OpenAPI spec) changes
    # what it declares: its messages and their fields, and the RPCs, routes
    # and operations whose declaration it holds. Their handlers, clients
    # and generated code are what the file reaches.
    files = [ident for ident, node in seeds.items() if node.get("file_node")]
    if files:
        declared = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (f:File) WHERE elementId(f) = id "
            "CALL { WITH f MATCH (f)-[:DECLARES]->(d) "
            "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
            # A compose file declares services; changing the file is not
            # changing their code.
            "AND NOT d:Component "
            "OPTIONAL MATCH (d)-[:CONTAINS|HAS_FIELD|HAS_COLUMN*1..3]->(m) "
            "WHERE m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
            "WITH d, collect(m) AS inside UNWIND [d] + inside AS s RETURN s "
            "UNION WITH f MATCH (s:Contract {repo_url: $repo_url, "
            "snapshot_id: $snapshot_id}) WHERE s.declared_in IS NOT NULL "
            "AND any(at IN CASE WHEN s.declared_in IS :: STRING "
            "THEN [s.declared_in] ELSE s.declared_in END "
            "WHERE at STARTS WITH f.path + ':') RETURN s } "
            "WITH DISTINCT s WHERE s.source_definition_id IS NULL "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node",
            ids=files,
            **scope,
        )
        for row in declared:
            seeds.setdefault(row["id"], row["node"])
    # A service (a component) that stops: what it produces stops with it.
    # Its outputs are the change: the tables and columns its code writes,
    # the destinations it publishes to, the routes and RPCs it serves and
    # the variables and Kubernetes metadata it sets. Their readers,
    # consumers and clients are what it affects, whether or not anything
    # calls the service itself.
    components = [
        row["id"] for row in found if row["node"].get("contract_kind") == "Component"
    ]
    if components:
        # A deployment unit runs the packages it deploys: they stop with it,
        # and what connects to them is cut off too.
        deployed = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (c) WHERE elementId(c) = id "
            "MATCH (c)-[:DEPLOYS]->(p:Component) "
            "WHERE p.repo_url = $repo_url AND p.snapshot_id = $snapshot_id "
            "WITH DISTINCT p AS s "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node",
            ids=components,
            **scope,
        )
        for row in deployed:
            seeds.setdefault(row["id"], row["node"])
        components = sorted(set(components) | {row["id"] for row in deployed})
        code = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (c) WHERE elementId(c) = id "
            "MATCH (f:File)-[:PART_OF]->(c) "
            "WHERE f.repo_url = $repo_url AND f.snapshot_id = $snapshot_id "
            "MATCH (f)-[:CONTAINS|DEFINES*1..10]->(m:Symbol) "
            "RETURN DISTINCT elementId(m) AS id",
            ids=components,
            **scope,
        )
        own = {row["id"] for row in code}
        for row in await _outputs(tx, own, scope):
            seeds.setdefault(row["id"], row["node"])
    return found[0]["node"], seeds


async def _outputs(tx, own, scope):
    """What the declarations ``own`` produce (``_SERVICE_OUTPUTS``): their
    own outputs and those of the declarations they call, a few calls down,
    since code writes and publishes through helpers and shared data
    libraries. Only ``own`` serve routes."""
    reached, frontier = set(own), sorted(own)
    for _ in range(_SERVICE_CALL_DEPTH):
        if not frontier or len(reached) >= _SERVICE_CALL_LIMIT:
            break
        step = []
        for start in range(0, len(frontier), 2000):
            step += await _rows(
                tx,
                "UNWIND $ids AS id MATCH (m) WHERE elementId(m) = id "
                "MATCH (m)-[:CALLS|DISPATCHES_TO]->(d:Symbol) "
                "WHERE d.repo_url = $repo_url "
                "AND d.snapshot_id = $snapshot_id "
                "RETURN DISTINCT elementId(d) AS id",
                ids=frontier[start : start + 2000],
                **scope,
            )
        frontier = sorted({row["id"] for row in step} - reached)
        reached.update(frontier)
    outputs = []
    ids = sorted(reached)
    for start in range(0, len(ids), 2000):
        outputs += await _rows(
            tx,
            "UNWIND $ids AS id MATCH (m) WHERE elementId(m) = id "
            "MATCH (m)-[r:" + "|".join(_SERVICE_OUTPUTS) + "]->(s) "
            "WHERE s.repo_url = $repo_url AND s.snapshot_id = $snapshot_id "
            "AND (type(r) <> 'HANDLES' OR id IN $own) "
            "WITH DISTINCT s, type(r) AS kind "
            "RETURN elementId(s) AS id, s " + _NODE + " AS node, kind",
            ids=ids[start : start + 2000],
            own=sorted(own),
            **scope,
        )
    # Fields of stored records they write (a field inside a JSON column's
    # value, as instance.status.exposedPorts): code in any process reading
    # the record back from its table reads them.
    stored = None
    for start in range(0, len(ids), 2000):
        written = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (m) WHERE elementId(m) = id "
            "MATCH (m)-[:WRITES_FIELD]->(s:Field)<-[:CONTAINS]-(t:Symbol) "
            "WHERE s.repo_url = $repo_url AND s.snapshot_id = $snapshot_id "
            "WITH DISTINCT s, t "
            "RETURN elementId(s) AS id, elementId(t) AS owner, s "
            + _NODE
            + " AS node, 'WRITES_FIELD' AS kind",
            ids=ids[start : start + 2000],
            **scope,
        )
        if written and stored is None:
            stored = await _stored_types(tx, scope["repo_url"], scope["snapshot_id"])
        outputs += [row for row in written if row["owner"] in stored]
    return sorted(outputs, key=lambda r: r["node"].get("qualified_name") or "")


# The types of stored records: entities mapped to a table (or to columns),
# what they implement or extend, and the types of their fields, a few
# levels down (a JSON column's value type and the types inside it). Only a
# field's type (a use on the field's own line) or an alias's is part of the
# record: a type the class uses elsewhere (a decorator argument such as
# TypeORM.UUID_COLUMN_TYPE, a method's parameter) is not data it stores.
_STORED_TYPES = (
    "MATCH (e:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE EXISTS { (e)-[:MAPS_TO]->(:DbTable) } "
    "OR EXISTS { (e)-[:MAPS_COLUMN]->(:DbColumn) } "
    "MATCH p = (e)-[:CONTAINS|USES_TYPE|IMPLEMENTS|INHERITS_FROM*0..6]->(t) "
    "WHERE NOT t:Field AND all(n IN nodes(p) WHERE n:Field OR n:Class "
    "OR n:Interface OR n:Struct OR n:TypeAlias) "
    "AND all(r IN relationships(p) WHERE type(r) <> 'USES_TYPE' "
    "OR startNode(r):TypeAlias OR (startNode(r):Field AND (r.line IS NULL "
    "OR startNode(r).start_line IS NULL OR r.line = startNode(r).start_line))) "
    "RETURN DISTINCT elementId(t) AS id"
)
# Facts read once per snapshot (``snapshot_cached``), by their complete
# marker's node and content hash: a complete snapshot never changes, and a
# snapshot deleted and written again gets a new marker node.
_SNAPSHOT_CACHE = OrderedDict()
_SNAPSHOT_CACHED = 32


# The snapshot's complete marker, kept with its rows (``snapshot_cached``).
_MARKER = ("complete marker",)


async def snapshot_cached(tx, repo_url, snapshot_id, name, read):
    """``await read()`` for a complete snapshot, read once and kept: a
    question asking about every declaration (or every unlinked call) of a
    snapshot answers the same until the snapshot is written again. Reads
    started at once share one read. A snapshot not marked complete is read
    every time."""
    # Within a read keeping the snapshot's rows (``_snapshot_reads``), the
    # snapshot is taken as unchanged: its marker is read once there too.
    memo = _SNAPSHOT_ROWS.get()
    marker = memo.get(_MARKER) if memo is not None else None
    if marker is None:
        marker = await _rows(
            tx,
            "MATCH (s:AnalysisSnapshot {repo_url: $repo_url, "
            "snapshot_id: $snapshot_id, status: 'complete'}) "
            "RETURN elementId(s) AS id, s.content_hash AS hash",
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        if memo is not None and len(marker) == 1:
            memo[_MARKER] = marker
    if len(marker) != 1:
        return await read()
    key = (repo_url, snapshot_id, marker[0]["id"], marker[0]["hash"], name)
    held = _SNAPSHOT_CACHE.get(key)
    if held is not None:
        try:
            return await asyncio.shield(held)
        except asyncio.CancelledError:
            if not held.done():
                raise
        except Exception:  # noqa: BLE001 - the read that failed was another's
            pass
        # The question that started the read failed (its transaction
        # closed): this one reads on its own.
        return await read()
    held = asyncio.get_running_loop().create_task(read())
    _SNAPSHOT_CACHE[key] = held
    while len(_SNAPSHOT_CACHE) > _SNAPSHOT_CACHED:
        _SNAPSHOT_CACHE.popitem(last=False)
    try:
        return await held
    except BaseException:
        # A failed read is not kept: the next question reads again.
        if _SNAPSHOT_CACHE.get(key) is held:
            _SNAPSHOT_CACHE.pop(key, None)
        raise


async def _stored_types(tx, repo_url, snapshot_id):
    """The ids of ``_STORED_TYPES`` in a snapshot, read once per snapshot:
    the query scans every declaration of it."""
    scope = {"repo_url": repo_url, "snapshot_id": snapshot_id}

    async def read():
        return frozenset(row["id"] for row in await _rows(tx, _STORED_TYPES, **scope))

    return await snapshot_cached(tx, repo_url, snapshot_id, "stored types", read)


# How many calls down a stopped service's outputs are looked for, and how
# many declarations at most.
_SERVICE_CALL_DEPTH = 4
_SERVICE_CALL_LIMIT = 20000
_SERVICE_OUTPUTS = (
    "WRITES",
    "WRITES_COLUMN",
    "PUBLISHES",
    "HANDLES",
    "SETS_ENV",
    "SETS_CONFIG",
    "SETS_METADATA",
)


# Generated accessors that change a message field rather than read it.
_MUTATOR = re.compile(r"(set|clear|has|add)[A-Z]")


# Hops that hand a message held whole on whole: a getter's callers, and
# what they pass it to.
_WHOLE_HOPS = ("CALLS", PASSES_VALUE, RECEIVES_VALUE, "DISPATCHES_TO")


# The lines a function declaration spans.
_FUNCTION_SPANS = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "RETURN id, n.start_line AS start, n.end_line AS end"
)
_FUNCTION_KINDS = ("Function", "Method")

# The files of the code generated from the messages a contract carries.
_GENERATED_LANGUAGES = (
    "UNWIND $ids AS id MATCH (c) WHERE elementId(c) = id "
    "OPTIONAL MATCH (c)-[:CARRIES]->(:ProtoMessage)<-[:GENERATED_FROM]-(s:Symbol) "
    "RETURN id, collect(DISTINCT s.file_path) AS files"
)


def _script_language(file):
    """The language family a source file's generated code is read in:
    TypeScript and JavaScript share one, as a client in either reads the
    other's generated code."""
    if not file:
        return None
    suffix = file.rpartition(".")[2].lower()
    if suffix in ("ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts"):
        return "script"
    return suffix or None


def _answers_with(rows, carrying, read, received):
    """Whether a handler holding the value (on the ``carrying`` lines)
    answers with it: a return statement takes it, or a call that carries
    it is made on one of the handler's parameters (``res.json(rows)``,
    ``json.NewEncoder(w).Encode(x)``, ``c.JSON(200, x)``) or is given one
    beside it (``writeJSON(w, x)``): the response the handler was handed.
    Only a call into code outside the repository counts that way (the
    response object's own methods, an encoder): a call into the
    repository's own code hands the value to that code, which the walk
    follows and judges itself, however the call reaches it (``c.App.Save(x)``
    is made on a field of the handler's context parameter, and saves). A
    handler indexed without return facts (``return_sources``) answers with
    what it holds, as before."""
    returns = next((row.get("returns") for row in rows), None)
    if returns is None:
        return True
    for entry in returns:
        tokens = entry.split(":", 1)[1].split(",")
        if any(t.isdigit() and int(t) in carrying for t in tokens):
            return True
    for row in rows:
        if row["kind"] != "HAS_UNRESOLVED_CALL":
            continue
        entries = row.get("value_from") or ()
        if not any(_carries(e, read, received) for e in entries):
            continue
        if row.get("receiver_from"):
            return True
        if any(
            not _carries(e, read, received)
            and any(t.startswith("p") for t in e.split(":", 1)[1].split(","))
            for e in entries
        ):
            return True
    return False


def _carries(entry, lines, received):
    """Whether a call argument's sources (``"i:tokens"``) carry the value:
    one of the value's read ``lines``, or a parameter in ``received``
    (positions, ``"*"`` for any)."""
    for token in entry.split(":", 1)[1].split(","):
        if token.startswith("p"):
            if "*" in received or token[1:] in received:
                return True
        elif token and int(token) in lines:
            return True
    return False


def _got_back(node, parent):
    """The contract whose response ``node`` holds the value from, when a
    request of its process got it back (``RECEIVES_RESPONSE``), by its
    parent chain within the process; else None."""
    seen = set()
    while node in parent and node not in seen:
        seen.add(node)
        hop = parent[node][1]
        if hop == RECEIVES_RESPONSE:
            return parent[node][0]
        if hop in (RECEIVES_VALUE, SENDS_VALUE, RESPONDS_VALUE, "HANDLES", "REQUESTS"):
            return None
        node = parent[node][0]
    return None


def _value_changes(value, parent, depth):
    """Whether the walk reached the data node ``value`` as changed: the
    change is it, writes or sets it, or it is read from such a node (a
    field a decoder fills from a variable the change sets)."""
    seen = set()
    while value not in seen:
        seen.add(value)
        if depth.get(value) == 0:
            return True
        hop = parent.get(value)
        if hop is None:
            return False
        if hop[1] in VALUE_CHANGES:
            return True
        if hop[1] not in VALUE_READS:
            return False
        value = hop[0]
    return False


_WRAPPER_STATE = (
    "UNWIND $frontier AS id "
    "MATCH (t) WHERE elementId(t) = id "
    # A wrapper: it implements the interface method it calls, or one of
    # the same interface method's implementations.
    "MATCH (i)-[:DISPATCHES_TO]->(t) "
    "MATCH (t)-[w:CALLS]->(m) "
    "WHERE w.line IS NOT NULL AND (m = i OR (i)-[:DISPATCHES_TO]->(m)) "
    "WITH t, collect(DISTINCT w.line) AS wrapped "
    # Its type: the type that contains it, or (a Go method) its receiver's
    # type, which its signature uses and it is named after.
    "CALL { WITH t MATCH (owner)-[:CONTAINS]->(t) "
    "WHERE owner:Class OR owner:Struct RETURN owner "
    "UNION WITH t MATCH (t)-[:SIGNATURE_USES]->(owner:Struct) "
    "WHERE t.name = owner.name + '.' + split(t.name, '.')[-1] "
    "RETURN owner } "
    "MATCH (t)-[k:CALLS]->() WHERE k.value_from IS NOT NULL AND NOT k.line IN wrapped "
    "WITH t, owner, wrapped, collect(DISTINCT [k.line, k.value_from]) AS calls "
    # What it holds: its type's fields, and the fields of what one of them
    # holds (a root store's caches).
    "MATCH (t)-[f:READS_FIELD]->(field:Field) "
    "WHERE ((owner)-[:CONTAINS]->(field) "
    "OR EXISTS { (owner)-[:CONTAINS]->(:Field)-[:USES_TYPE]->()-[:CONTAINS]->(field) }) "
    # Not a field holding the wrapper's own container (a root store whose
    # field holds the wrapper): reading it reaches everything it holds.
    "AND NOT EXISTS { (field)-[:USES_TYPE]->()-[:CONTAINS]->(:Field)"
    "-[:USES_TYPE]->(owner) } "
    "RETURN elementId(t) AS target, wrapped, calls, t.return_sources AS returns, "
    "collect([elementId(field), coalesce(f.lines, [f.line])]) AS fields"
)
_FIELD_USERS = (
    "UNWIND $pairs AS pair "
    "MATCH (field) WHERE elementId(field) = pair.field "
    "MATCH (d)-[r:READS_FIELD]->(field) "
    "WHERE elementId(d) <> pair.target "
    "AND d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    # Not another wrapper beside it (each method of an authorization
    # layer using the layer's authorizer): it keeps what it wraps.
    "AND NOT EXISTS { MATCH (d)-[:CALLS]->(m) WHERE EXISTS { "
    "MATCH (i)-[:DISPATCHES_TO]->(d) WHERE i = m OR (i)-[:DISPATCHES_TO]->(m) } } "
    "RETURN pair.target AS target, elementId(d) AS dependent, "
    "'" + KEEPS + "' AS type, r.line AS line, r.evidence_type AS evidence, "
    "null AS caught, null AS handling, null AS result_use, null AS returned, "
    "d {.qualified_name, .name, .kind, file: coalesce(d.file_path, d.path), "
    ".start_line, file_node: d:File, contract: false, contract_kind: null} AS node"
)


def _from_lines(value_from, lines):
    """Whether a call's ``value_from`` has an argument whose value comes
    from one of ``lines``."""
    for entry in value_from or ():
        _, _, sources = entry.partition(":")
        if any(part.isdigit() and int(part) in lines for part in sources.split(",")):
            return True
    return False


def _chained_lines(return_sources, wrapped):
    """The lines of the return statements that start on a line of
    ``wrapped``, after it."""
    lines = set()
    for entry in return_sources or ():
        line, _, sources = entry.partition(":")
        if line.isdigit() and int(line) in wrapped:
            lines.update(
                int(part)
                for part in sources.split(",")
                if part.isdigit() and int(part) > int(line)
            )
    return lines


def _returns_early(return_sources, before, read):
    """Whether a return statement before line ``before`` returns a value
    (not only constants or an error) or reads one of the fields (on lines
    ``read``): what a cache found, without calling through.
    ``return_sources``: ``"line:tokens"`` per return statement."""
    for entry in return_sources or ():
        line, _, sources = entry.partition(":")
        if not line.isdigit() or int(line) >= before:
            continue
        if int(line) in read or any(
            part.isdigit() and part != line for part in sources.split(",")
        ):
            return True
    return False


async def _kept_rows(tx, frontier, params):
    """Rows (KEEPS) from each wrapper in ``frontier`` to the other readers
    of the fields it keeps the wrapped method's result in: the fields it
    reads on a line of a call taking an argument whose value comes from the
    wrapped call (``cache.Set(key, result)``), not on the wrapped call's
    own line (the field holding what it wraps)."""
    pairs = []
    for start in range(0, len(frontier), 2000):
        for row in await _rows(
            tx, _WRAPPER_STATE, frontier=frontier[start : start + 2000], **params
        ):
            wrapped = set(row["wrapped"])
            read = {line for _, lines in row["fields"] for line in lines}
            if not _returns_early(row["returns"], min(wrapped), read):
                continue
            # A call taking the wrapped call's result, or (a promise's
            # callback) in the statement returning what the wrapped call
            # leads to: ``return inner.get(id).then(r => cache.set(r))``.
            chained = _chained_lines(row["returns"], wrapped)
            keeping = {
                line
                for line, value_from in row["calls"]
                if line > min(wrapped)
                and (line in chained or _from_lines(value_from, wrapped))
            }
            # A cache: it looks the field up before the wrapped call, and
            # keeps the result in it after.
            pairs += [
                {"target": row["target"], "field": field}
                for field, lines in row["fields"]
                if keeping.intersection(lines)
                and not wrapped.intersection(lines)
                and min(lines) < min(wrapped)
            ]
    rows = []
    for start in range(0, len(pairs), 2000):
        rows += await _rows(
            tx,
            _FIELD_USERS,
            pairs=pairs[start : start + 2000],
            repo_url=params["repo_url"],
            snapshot_id=params["snapshot_id"],
        )
    return rows


# A field of a message generated from a protobuf message.
_GENERATED_MESSAGE_FIELD = (
    "(EXISTS { (f)<-[:CONTAINS]-(:Symbol)-[:GENERATED_FROM]->"
    "(:ProtoMessage) } "
    "OR EXISTS { (f)-[:GENERATED_FROM]->(:ProtoField) })"
)
# A field of a contract's message: its type is in the signature of code
# handling, requesting or carrying a contract's messages, or is generated
# from a protobuf message.
_MESSAGE_FIELD = (
    "(EXISTS { (f)<-[:CONTAINS]-(:Symbol)<-[:SIGNATURE_USES]-"
    "(:Symbol)-[:HANDLES|REQUESTS|CARRIES_MESSAGE]->(:Contract) } "
    "OR " + _GENERATED_MESSAGE_FIELD + ")"
)
_FIELD_LINES = (
    "UNWIND $nodes AS x "
    "MATCH (n) WHERE elementId(n) = x.id AND n.source_code IS NOT NULL "
    "WITH x, split(n.source_code, '\\n') AS lines, "
    "coalesce(n.source_start_line, n.start_line) AS first "
    "UNWIND x.lines AS line "
    "WITH x, lines, line, line - first AS i "
    "WHERE i >= 0 AND i < size(lines) "
    "RETURN x.id AS id, line, lines[i] AS text"
)


# A line a node's source does not hold (``_instance_writes``).
class _NoLine:
    """A line the snapshot does not hold, kept in the rows memo; the same
    object again when the memo is read back from disk (``snapshot_store``)."""

    def __reduce__(self):
        return "_NO_LINE"


_NO_LINE = _NoLine()


def _initializes(text, name, column=None):
    """Whether the line ``text`` sets the field ``name`` only as it builds
    a new object: a key of a literal (``User{ID: id}``, ``{ id: x }``), a
    keyword of a constructor call (``User(id=x)``), never a member of an
    object that exists already (``u.ID = id``, ``self.id = x``). At
    ``column`` (0-based) when the write's position is known, else at every
    place the line names the field."""
    found = False
    for match in re.finditer(r"(?<![\w$])" + re.escape(name) + r"\b", text):
        if column is not None and match.start() != column:
            continue
        before = text[: match.start()].rstrip()
        after = text[match.end() :].lstrip()
        if before.endswith((".", "->")):
            return False
        if re.match(r":(?![:=])|=(?![=>])", after):
            found = True
        elif column is not None:
            return False
    return found


async def _instance_writes(tx, writes):
    """{(holder, field)}: of the ``writes`` (a ``WRITES_FIELD`` row, and the
    lines its holder holds the value on), those where the value goes into
    a field only as a new object is built (``_initializes``), on every line
    it is held on. The object carries the value from there by the code's own
    flow (what is returned, passed, stored); the field's readers elsewhere
    read the fields of other objects, so they do not hold it. A field of a
    message generated from a protobuf message (``_GENERATED_MESSAGE_FIELD``)
    still does: its readers, in every language's generated code, read the
    message the contract carries. A type only named in a handler's
    signature is not enough: handlers take their dependencies (a server, a
    store) as parameters too, and those are built the same way."""
    if not writes:
        return set()
    wanted = {}
    for row, held in writes:
        sites = [
            line
            for line in (row.get("lines") or [row["line"]])
            if isinstance(line, int) and line in held
        ]
        for line in sites:
            wanted[(row["target"], line)] = None
    # The lines a walk asks about again and again (every check, every
    # level) are read once while the snapshot is read (``_snapshot_reads``);
    # each node's source is split once for all its lines.
    memo = _SNAPSHOT_ROWS.get()
    if memo is None:
        memo = {}
    texts, asked, waiting = {}, {}, {}
    for pair in wanted:
        held = memo.get((_FIELD_LINES, pair))
        if held is None:
            asked.setdefault(pair[0], []).append(pair[1])
        elif isinstance(held, asyncio.Future):
            # Another walk is reading it now: waited for, not read again.
            waiting[pair] = held
        elif held is not _NO_LINE:
            texts[pair] = held
    if asked:
        loop = asyncio.get_running_loop()
        pending = {
            (node, line): loop.create_future()
            for node, lines in asked.items()
            for line in lines
        }
        for pair, future in pending.items():
            memo[_FIELD_LINES, pair] = future
        got = {}
        try:
            nodes = [{"id": node, "lines": lines} for node, lines in asked.items()]
            for start in range(0, len(nodes), 500):
                for row in await _rows(
                    tx, _FIELD_LINES, nodes=nodes[start : start + 500]
                ):
                    got[(row["id"], row["line"])] = row["text"] or ""
        except BaseException as error:
            for pair, future in pending.items():
                memo.pop((_FIELD_LINES, pair), None)
                future.set_exception(error)
                future.exception()  # read here: a waiter may not exist
            raise
        for pair, future in pending.items():
            memo[_FIELD_LINES, pair] = got.get(pair, _NO_LINE)
            future.set_result(got.get(pair, _NO_LINE))
        texts.update(got)
    for pair, future in waiting.items():
        held = await future
        if held is not _NO_LINE:
            texts[pair] = held
    found = set()
    for row, held in writes:
        name = ((row["node"] or {}).get("name") or "").rsplit(".", 1)[-1]
        if not name:
            continue
        sites = [
            line
            for line in (row.get("lines") or [row["line"]])
            if isinstance(line, int) and line in held
        ]
        column = (
            row.get("column") if len(sites) == 1 and sites == [row["line"]] else None
        )
        if sites and all(
            (row["target"], line) in texts
            and _initializes(
                texts[(row["target"], line)],
                name,
                column if isinstance(column, int) else None,
            )
            for line in sites
        ):
            found.add((row["target"], row["dependent"]))
    if found:
        messages = {
            got["id"]
            for got in await _rows(
                tx,
                "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id AND "
                + _GENERATED_MESSAGE_FIELD
                + " RETURN DISTINCT id",
                ids=sorted({field for _, field in found}),
            )
        }
        found = {pair for pair in found if pair[1] not in messages}
    return found


def _store_kinds(stores, line):
    """Whose object the declaration stores into on ``line``, from its
    ``field_store_lines`` (``syntax._field_store_lines``): ``pN``, ``r``,
    ``l``, ``g``; None when the index does not say (an older index, a line
    the parser did not read as a store)."""
    for entry in stores or ():
        at, _, kinds = entry.partition(":")
        if at == str(line):
            return set(kinds.split(",")) - {""}
    return None


# The classes (and the classes extending them) holding each field, and the
# places the project builds one: a call of the class itself (Python), or
# of its constructor with ``new`` (TypeScript, JavaScript, Java).
_CLASS_BUILDS = (
    "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id "
    "MATCH (owner:Class)-[:CONTAINS]->(f) "
    "MATCH (kind:Class)-[:INHERITS_FROM*0..5]->(owner) "
    "WITH id, [(s)-[:CALLS]->(kind) | s.file_path] + "
    "[(kind)-[:CONTAINS]->(:Method)<-[c:CALLS]-(s) WHERE c.call_kind = 'new' "
    "| s.file_path] AS built "
    "WITH id, collect(built) AS builds "
    "RETURN id, reduce(files = [], b IN builds | files + b) AS files"
)


async def _shared_instance_fields(tx, fields):
    """The ``fields`` held by a class the project builds at most once
    outside its tests (``_CLASS_BUILDS``), counting the classes extending
    it: a service a framework's container builds and hands to every class
    that asks for it, or one module-level instance. Code of any type that
    reads the field reads that one object, so a write into the
    declaration's own object reaches every reader, not only its own type's
    code. A class built in several places holds a field per object (a
    record, a value), and Go's structs, built by composite literals rather
    than calls, are never counted as shared."""
    classes = {
        row["id"]: [f for f in row["files"] if f and not _is_test(f)]
        for row in await _rows(tx, _CLASS_BUILDS, ids=fields)
    }
    return {field for field, files in classes.items() if len(files) <= 1}


async def _field_writes(tx, writes, scope=None):
    """{(holder, field): (stores, positions)} for the ``writes`` (a
    ``WRITES_FIELD`` row and the lines its holder holds the value on): how
    the value written into the field reaches code, by whose object the
    write goes into (``_store_kinds``) on the lines it is held on.
    ``stores``: "all" when every reader of the field reads it (an object
    any code can reach: a package variable, what a call returns, a
    protobuf message's field, or a write the index does not place), "own"
    when only the code of the field's own type does (the declaration's own
    object: its receiver, ``self``, ``this``), None when no reader does by
    the field alone (a new object, ``_initializes``, or a local the
    declaration holds: the object carries it on by the code's own flow). A
    field of a value stored whole inside a record's column (a
    ``_STORED_TYPES`` type that maps to no table itself, such as a JSON
    document) is read back from the table by code anywhere, so all its
    readers read it. A field of the mapped record itself is not: the record
    reaches its table through the write it is handed to, which the walk
    follows, and fields no column holds are never saved.
    ``positions``: the parameters whose objects it goes into, which the
    callers that hand them hold it in from then on (``FILLS_VALUE``); with
    no caller in the graph (a framework runs it), every reader of the field
    reads it too."""
    if not writes:
        return {}
    instance_only = await _instance_writes(tx, writes)
    found = {}
    for row, held in writes:
        key = (row["target"], row["dependent"])
        sites = [
            line
            for line in (row.get("lines") or [row["line"]])
            if isinstance(line, int) and line in held
        ] or [row["line"]]
        kinds = set()
        for line in sites:
            got = _store_kinds(row.get("stores"), line)
            if got is None:
                kinds.add("?")
            else:
                kinds |= got
        positions = {k[1:] for k in kinds if k.startswith("p")}
        if key in instance_only:
            stores = None
        elif kinds & {"?", "g"}:
            stores = "all"
        elif "r" in kinds:
            stores = "own"
        else:
            stores = None
        previous = found.get(key)
        if previous is not None:
            order = {"all": 2, "own": 1, None: 0}
            if order[previous[0]] > order[stores]:
                stores = previous[0]
            positions |= previous[1]
        found[key] = (stores, positions)
    handing = sorted(
        {key[0] for key, (stores, positions) in found.items() if positions}
    )
    if handing:
        called = {
            got["id"]
            for got in await _rows(
                tx,
                "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id AND ("
                "EXISTS { (:Symbol)-[r:CALLS]->(t) WHERE r.value_from IS NOT NULL } "
                "OR EXISTS { (:Symbol)-[r:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(t) "
                "WHERE r.value_from IS NOT NULL }) RETURN id",
                ids=handing,
            )
        }
        for key, (stores, positions) in list(found.items()):
            if positions and key[0] not in called and stores != "all":
                # Code no code of the graph calls (middleware, a handler, a
                # callback a framework runs): the object comes from outside
                # and goes on to whatever the framework hands it next.
                found[key] = ("all", positions)
    existing = [
        key[1]
        for key, (stores, positions) in found.items()
        if stores != "all" and key not in instance_only
    ]
    if existing and scope:
        owners = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id "
            "MATCH (t:Symbol)-[:CONTAINS]->(f) "
            "WHERE NOT EXISTS { (t)-[:MAPS_TO]->(:DbTable) } "
            "RETURN id, elementId(t) AS owner",
            ids=sorted(set(existing)),
        )
        if owners:
            records = await _stored_types(tx, scope["repo_url"], scope["snapshot_id"])
            saved = {row["id"] for row in owners if row["owner"] in records}
            for key, (stores, positions) in list(found.items()):
                if key[1] in saved and key not in instance_only:
                    found[key] = ("all", positions)
    owned = sorted({key[1] for key, (stores, _) in found.items() if stores == "own"})
    if owned:
        shared = await _shared_instance_fields(tx, owned)
        for key, (stores, positions) in list(found.items()):
            if stores == "own" and key[1] in shared:
                found[key] = ("all", positions)
    kept = [key[1] for key, (stores, _) in found.items() if stores != "all"]
    if kept:
        messages = {
            got["id"]
            for got in await _rows(
                tx,
                "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id AND "
                + _GENERATED_MESSAGE_FIELD
                + " RETURN DISTINCT id",
                ids=sorted(set(kept)),
            )
        }
        for key, (stores, positions) in list(found.items()):
            if key[1] in messages:
                # A message a contract carries: its readers, in every
                # language's generated code, read the message itself.
                found[key] = ("all", positions)
    return found


# The callers that hand a declaration its arguments, directly or through
# an interface method it implements.
_FILL_CALLERS = (
    "UNWIND $ids AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL { WITH t "
    "MATCH (c)-[r:CALLS]->(t) WHERE r.value_from IS NOT NULL "
    "RETURN c, r "
    "UNION WITH t "
    "MATCH (c)-[r:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(t) "
    "WHERE r.value_from IS NOT NULL RETURN c, r } "
    "WITH t, c, r WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "RETURN elementId(t) AS target, elementId(c) AS dependent, r.line AS line, "
    "r.value_from AS value_from, r.evidence_type AS evidence, "
    "c {.qualified_name, .name, .kind, file: coalesce(c.file_path, c.path), "
    ".start_line, file_node: false, contract: false, contract_kind: null} AS node "
    "ORDER BY target, node.qualified_name, line"
)


async def _fill_rows(tx, fills, state, scope, only=None):
    """``FILLS_VALUE`` rows: for each declaration in ``fills`` (and the
    parameter positions whose objects it stores the value into), its
    callers, which hold the value from the call on in what they hand it at
    those positions: the lines that object's variable takes its value from
    (``value_from``) and their own parameters it comes from, which their
    callers hand them in turn. ``state``: ``filled`` {caller: lines},
    ``fill_params`` {caller: positions}; a row is given only when it adds
    to them. ``only``: {declaration: the one caller whose object holds the
    value}, for a declaration that got the value from that caller: the
    objects its other callers hand it hold their own values."""
    if not fills:
        return []
    found = []
    fields = state.setdefault("fill_fields", {})
    outside = set()
    ids = sorted(fills)
    for start in range(0, len(ids), 2000):
        for row in await _rows(
            tx, _FILL_CALLERS, ids=ids[start : start + 2000], **scope
        ):
            wanted = fills.get(row["target"], set())
            if (only or {}).get(row["target"], row["dependent"]) != row["dependent"]:
                continue
            lines, params = set(), set()
            for entry in row["value_from"] or ():
                position, _, tokens = entry.partition(":")
                if position != "*" and position not in wanted:
                    continue
                handed = {t[1:] for t in tokens.split(",") if t.startswith("p")}
                taken = {int(t) for t in tokens.split(",") if t.isdigit()}
                lines |= taken
                if taken <= {row["line"]}:
                    # The caller hands on its own parameter as it is: the
                    # object is its caller's in turn. A local that only
                    # takes values from parameters is another object.
                    params |= handed
            if not lines and not params:
                continue
            if isinstance(row["line"], int):
                lines.add(row["line"])
            caller = row["dependent"]
            had = state["filled"].setdefault(caller, set())
            had_params = state["fill_params"].setdefault(caller, set())
            if lines <= had and params <= had_params:
                continue
            had |= lines
            had_params |= params
            if params:
                kept = fields.get(row["target"], [])
                if kept:
                    held = fields.setdefault(caller, [])
                    held.extend(r for r in kept if r not in held)
                    outside.add(caller)
            found.append(
                {
                    "target": row["target"],
                    "dependent": caller,
                    "type": FILLS_VALUE,
                    "line": row["line"],
                    "evidence": row["evidence"],
                    "caught": None,
                    "handling": None,
                    "node": row["node"],
                    "received": tuple(sorted(params)),
                }
            )
    if outside:
        called = {
            got["id"]
            for got in await _rows(
                tx,
                "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id AND ("
                "EXISTS { (:Symbol)-[r:CALLS]->(t) WHERE r.value_from IS NOT NULL } "
                "OR EXISTS { (:Symbol)-[r:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(t) "
                "WHERE r.value_from IS NOT NULL }) RETURN id",
                ids=sorted(outside),
            )
        }
        own = state.setdefault("own", {})
        for caller in sorted(outside - called):
            # The object came from code outside the graph (a framework, an
            # exported entry point), which goes on to hand it anywhere: every
            # reader of the field reads what was stored in it.
            for row in fields.get(caller, ()):
                own[row["dependent"]] = False
                found.append(
                    {
                        # The declaration that stored it, which the walk
                        # has reached; the caller may only be reached by
                        # this same step.
                        "target": row["target"],
                        "dependent": row["dependent"],
                        "type": STORES_VALUE,
                        "line": row["line"],
                        "evidence": row["evidence"],
                        "caught": None,
                        "handling": None,
                        "node": row["node"],
                        "received": (),
                    }
                )
    return found


async def _value_rows(
    tx,
    frontier,
    parent,
    depth,
    received,
    carriers,
    sinks,
    responding,
    fielded,
    scope,
    whole=frozenset(),
    holding=None,
    state=None,
):
    """The value hops from ``frontier``: rows as the walk step gives them,
    with ``received``, the parameter positions each callee gets the value
    in. ``carriers``: {node: the lines it holds the changed value on}, the
    readers of the value and the callers that take what a carrier returns;
    the frontier's are added. ``sinks``: {node: the lines it passes the
    value to code outside the repository on}; the frontier's are added.
    ``responding``: the contracts whose handlers answer with the value; the
    frontier's are added. ``fielded``: the declarations that store the
    value in a field; the frontier's are added. ``holding``: {node: (the
    lines it holds the value on, the lines it reads it on)}; the
    frontier's are added. ``state``: what callees store into the objects
    the frontier handed them (``_fill_rows``: ``filled``, ``fill_params``)
    and the fields only their own type's code reads the value from
    (``own``: {field: True}); updated."""
    if state is None:
        state = {"filled": {}, "fill_params": {}, "own": {}}
    reads, receivers, contracts, answering, fields = [], set(), set(), set(), set()
    lines = defaultdict(set)
    # Callers a callee filled an object of: they hold the value from the
    # call on, and pass on what they were handed in turn.
    fills = defaultdict(set)
    only = {}
    for node in frontier:
        if state["filled"].get(node):
            lines[node].update(state["filled"][node])
        if state["fill_params"].get(node):
            received.setdefault(node, set()).update(state["fill_params"][node])
            receivers.add(node)
            fills[node] |= state["fill_params"][node]
    returning = await _returning(
        tx,
        {
            parent[node][0]
            for node in frontier
            if node in parent
            and parent[node][1] == "CALLS"
            and parent[node][0] in carriers
        },
        carriers,
        received,
    )
    for node in frontier:
        hop = parent.get(node)
        if hop is None:
            continue
        if hop[1] in VALUE_READS:
            value = hop[0]
            if _value_changes(value, parent, depth):
                reads.append({"id": node, "value": value})
        elif (
            hop[1] == "CALLS"
            and hop[0] in returning
            and len(hop) > 6
            and hop[6] not in (None, "dropped")
            and isinstance(hop[2], int)
        ):
            # A caller that takes what a carrier returns holds the value on
            # the line of the call.
            lines[node].add(hop[2])
        elif (
            hop[1] == RECEIVES_RESPONSE
            or (hop[1] == "REQUESTS" and hop[0] in responding)
        ) and isinstance(hop[2], int):
            # A client gets the value back from its request.
            lines[node].add(hop[2])
        elif hop[1] in (PASSES_VALUE, RECEIVES_VALUE):
            receivers.add(node)
        elif hop[1] == STORES_VALUE:
            # A message field holding the value: its twins in other
            # languages' generated code hold it too.
            fields.add(node)
        elif hop[1] == SENDS_VALUE:
            contracts.add(node)
        elif hop[1] == RESPONDS_VALUE or (
            hop[1] == "HANDLES" and carriers.get(hop[0]) and hop[0] not in fielded
        ):
            # A contract whose handler holds the value answers with it.
            responding.add(node)
            answering.add(node)
    if not (reads or receivers or contracts or answering or lines or fields):
        return []
    scope_ids = dict(repo_url=scope["repo_url"], snapshot_id=scope["snapshot_id"])
    if reads:
        for row in await _rows(
            tx, _VALUE_READ_LINES, pairs=reads, reads=list(VALUE_READS)
        ):
            lines[row["id"]].update(row["lines"])
    ids = sorted(
        {x["id"] for x in reads}
        | set(lines)
        | receivers
        | contracts
        | answering
        | fields
    )
    # The lines a receiver reads the parameters it gets the value in on
    # (``parameter_lines``): a field it stores one of them in holds it.
    stored = defaultdict(set)
    if receivers:
        for row in await _rows(tx, _PARAMETER_LINES, ids=sorted(receivers)):
            got = received.get(row["id"], set())
            # A message it receives whole: a field it reads of it is part
            # of the value.
            parts = row["parts"] if row["id"] in whole else None
            for entry in (row["used"] or []) + (parts or []):
                line, _, positions = entry.partition(":")
                if "*" in got or got & set(positions.split(",")):
                    stored[row["id"]].add(int(line))
    for node, held in lines.items():
        carriers.setdefault(node, set()).update(held)
    found = []
    out = defaultdict(list)
    for start in range(0, len(ids), 2000):
        for row in await _rows(tx, _VALUE_OUT, ids=ids[start : start + 2000], **scope):
            out[row["target"]].append(row)
    by_field = state.get("by_field", set()) & answering
    generated = {}
    if by_field:
        for row in await _rows(tx, _GENERATED_LANGUAGES, ids=sorted(by_field)):
            generated[row["id"]] = {_script_language(file) for file in row["files"]} - {
                None
            }
    # The lines a call takes the value as an argument on: a field write on
    # such a line puts it into the object the field holds
    # (``subject.next(v)``, ``signal.set(v)``), whose readers get it.
    # So does a field store whose stored value takes it (``this.all =
    # [...mapped]``, ``self.rows = rows``), by the sources the index
    # recorded for it (``field_store_sources``).
    putting = {
        target: {
            row["line"]
            for row in out.get(target, ())
            if row["kind"] in ("CALLS", "HAS_UNRESOLVED_CALL")
            and isinstance(row["line"], int)
            and any(
                _carries(entry, lines.get(target, set()), received.get(target, set()))
                for entry in row["value_from"] or ()
            )
        }
        | {
            int(entry.partition(":")[0])
            for entry in next(iter(out.get(target, ())), {}).get("store_sources") or ()
            if _carries(entry, lines.get(target, set()), received.get(target, set()))
        }
        for target in ids
    }
    # Whose object each field write puts the value in: a new or local one
    # carries it on by the code's own flow, a parameter's back to the
    # callers that handed it, the declaration's own object to its type's
    # code; only an object any code reaches gives it to every reader.
    writes = await _field_writes(
        tx,
        [
            (row, lines.get(target, set()) | stored.get(target, set()))
            for target in ids
            for row in out.get(target, ())
            if row["kind"] == "WRITES_FIELD"
            and (
                row["line"] in lines.get(target, ())
                or row["line"] in stored.get(target, ())
                or row["line"] in putting[target]
            )
        ],
        scope_ids,
    )
    for target in ids:
        rows = out.get(target, [])
        if target in contracts:
            for row in rows:
                if row["kind"] == "HANDLES" and not row["node"].get("contract"):
                    found.append((row, RECEIVES_VALUE, ("*",)))
            continue
        if target in answering:
            # A contract whose handler put the value in a field of its
            # response message: a client whose language has that message's
            # generated code reads the field there (SAME_FIELD); one without
            # it (the code is generated at build time, not committed) cannot
            # be told apart by field, so it gets the whole response.
            typed = generated.get(target) if target in by_field else None
            for row in rows:
                if row["kind"] == "REQUESTED_BY" and not row["node"].get("contract"):
                    if (
                        typed is not None
                        and _script_language(row["node"].get("file")) in typed
                    ):
                        continue
                    found.append((row, RECEIVES_RESPONSE, ()))
            continue
        if target in fields:
            for row in rows:
                if row["kind"] == SAME_FIELD and not _MUTATOR.match(
                    (row["node"].get("name") or "").rsplit(".", 1)[-1]
                ):
                    # A getter returns the value to its callers.
                    found.append((row, SAME_FIELD, ()))
                    carriers.setdefault(row["dependent"], set())
            continue
        read, got = lines.get(target, set()), received.get(target, set())
        if got:
            # An interface method (a JSON-RPC or RPC handler an interface
            # declares) receives the value in each implementation.
            for row in rows:
                if row["kind"] == "DISPATCHES_TO":
                    found.append((row, PASSES_VALUE, tuple(sorted(got))))
                elif row["kind"] == SAME_FIELD and target in receivers:
                    # A generated message setter stores the value in the
                    # message's field, in every language's generated code.
                    found.append((row, STORES_VALUE, ()))
                    fielded.add(target)
        carrying = set(read)
        if holding is not None:
            kept = holding.setdefault(target, (set(), set()))
            kept[1].update(r for r in read if isinstance(r, int))
        for row in rows:
            if row["kind"] not in ("CALLS", "HAS_UNRESOLVED_CALL"):
                continue
            positions = sorted(
                {
                    entry.split(":", 1)[0]
                    for entry in row["value_from"] or ()
                    if _carries(entry, read, got)
                }
            )
            if not positions:
                continue
            carrying.add(row["line"])
            if row["kind"] == "HAS_UNRESOLVED_CALL" and isinstance(row["line"], int):
                sinks.setdefault(target, set()).add(row["line"])
            if row["kind"] == "CALLS" and not row["node"].get("contract"):
                found.append((row, PASSES_VALUE, tuple(positions)))
        if holding is not None:
            holding[target][0].update(c for c in carrying if isinstance(c, int))
        for row in rows:
            if row["kind"] == "REQUESTS" and row["line"] in carrying:
                found.append((row, SENDS_VALUE, ()))
            elif row["kind"] == "WRITES_FIELD" and (
                row["line"] in read
                or row["line"] in stored.get(target, ())
                or row["line"] in putting[target]
            ):
                stores, positions = writes.get(
                    (target, row["dependent"]), ("all", set())
                )
                fills[target] |= positions
                if positions and parent.get(target, (None, None))[1] in (
                    PASSES_VALUE,
                    RECEIVES_VALUE,
                ):
                    # Handed the value by one caller: only that caller's
                    # object holds it after the call, not the objects its
                    # other callers hand it.
                    only[target] = parent[target][0]
                if stores is None and positions:
                    # Kept until a caller that hands the object on as it
                    # was handed has no caller itself (``_fill_rows``).
                    state.setdefault("fill_fields", {}).setdefault(target, []).append(
                        row
                    )
                if stores is not None:
                    found.append((row, STORES_VALUE, ()))
                    fielded.add(target)
                    own = state["own"]
                    if stores == "all":
                        own[row["dependent"]] = False
                    else:
                        own.setdefault(row["dependent"], True)
        if target in fielded:
            # A handler that puts the value in a field (of its response
            # message) answers with it there: the field's readers get it,
            # not everything a client does with the whole response; clients
            # without the message's generated code get the whole response
            # (``by_field``).
            for row in rows:
                if row["kind"] == "SERVES" and row["node"].get("contract"):
                    found.append((row, RESPONDS_VALUE, ()))
                    state.setdefault("by_field", set()).add(row["dependent"])
            continue
        if not read or not _answers_with(rows, carrying, read, got):
            continue
        for row in rows:
            if row["kind"] == "SERVES" and row["node"].get("contract"):
                # A handler that reads the value, or takes it from what it
                # calls, and returns it or writes it to its response,
                # answers with it.
                found.append((row, RESPONDS_VALUE, ()))
    return [
        {
            "target": row["target"],
            "dependent": row["dependent"],
            "type": kind,
            "line": row["line"],
            "evidence": row["evidence"],
            "caught": None,
            "handling": None,
            "node": row["node"],
            "received": positions,
        }
        for row, kind, positions in found
    ] + await _fill_rows(
        tx,
        {node: got for node, got in fills.items() if got},
        state,
        scope_ids,
        only,
    )


# Hops by which code depends on code, carrying no value.
_PLAIN = ("CALLS", "DISPATCHES_TO", "REFERENCES_FUNCTION", RUNS)


def _same_owner(field, reader):
    """Whether ``reader`` is code of the type that declares ``field``: its
    name is the type's (``Type.member``) and it sits in the field's package
    directory (Go) or file."""
    owner = (field.get("name") or "").rsplit(".", 1)[0]
    name = reader.get("name") or ""
    if "." not in (field.get("name") or "") or not name.startswith(owner + "."):
        return False
    here, there = field.get("file") or "", reader.get("file") or ""
    if here.endswith(".go"):
        return here.rsplit("/", 1)[0] == there.rsplit("/", 1)[0]
    return here == there


def _takes_value(row, dependent, target, parent, received, upgraded):
    """Whether ``row`` passes the changed value to ``dependent``, which the
    walk reached before by a plain hop (``_PLAIN``) only, and not on the way
    to ``target``."""
    if row["type"] not in (PASSES_VALUE, RECEIVES_VALUE):
        return False
    if dependent in received or dependent in upgraded:
        return False
    if parent.get(dependent, (None, None))[1] not in _PLAIN:
        return False
    node, seen = target, set()
    while node in parent and node not in seen:
        if node == dependent:
            return False
        seen.add(node)
        node = parent[node][0]
    return node != dependent


_PACKAGE_LINES = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "MATCH (n)-[r:USES_PACKAGE]->(p:ExternalPackage) "
    "RETURN id, p.ecosystem AS ecosystem, p.name AS name, "
    "coalesce(r.lines, [r.line]) AS lines"
)


# Hops that keep a value in one process's memory: a call, a value passed
# as an argument, stored in a field and read from it, an interface method's
# implementation.
_IN_PROCESS = (
    "CALLS",
    PASSES_VALUE,
    FILLS_VALUE,
    STORES_VALUE,
    "READS_FIELD",
    "READS_VALUE",
    "DISPATCHES_TO",
)


def _home(row, nodes, home, component_of, messages):
    """The component whose process holds the value along ``row``: its
    target's, for an in-process hop from what holds the value in memory
    (a declaration the value is passed to or stored by); None otherwise,
    and for a field of a contract's message (``messages``): the message
    travels to the contract's other side."""
    if row["type"] not in _IN_PROCESS:
        return None
    if messages.get(row["target"]) or messages.get(row["dependent"]):
        return None
    target = row["target"]
    if target in home:
        return home[target]
    if row["type"] in (PASSES_VALUE, STORES_VALUE):
        return component_of.get(nodes[target].get("file"))
    return None


# ``messages``' entry for the stored record types, found once a walk.
_STORED = ("stored record types",)


async def _process_bounds(
    tx, rows, nodes, home, component_of, allowed, messages, repo_url, snapshot_id
):
    """Fill ``component_of`` (file: component) for the files of ``rows``'
    in-process hops, ``allowed`` (component: itself and the components
    it requires, transitively) for the components holding the value, and
    ``messages`` (field: whether it carries no process: its type is a
    contract's message (a declaration handling, requesting or carrying a
    contract's messages has it in its signature, or it is generated from a
    protobuf message), or a stored record's, read back from its table)."""
    fields = set()
    for row in rows:
        if row["type"] == "READS_FIELD":
            fields.add(row["target"])
        elif row["type"] == STORES_VALUE:
            fields.add(row["dependent"])
    fields -= set(messages)
    if fields:
        found = {
            row["id"]
            for row in await _rows(
                tx,
                "UNWIND $ids AS id "
                "MATCH (f) WHERE elementId(f) = id AND " + _MESSAGE_FIELD + " "
                "RETURN DISTINCT id",
                ids=sorted(fields),
            )
        }
        # A field of a stored record (``_STORED_TYPES``) is read back from
        # its table by code in any process.
        owners = await _rows(
            tx,
            "UNWIND $ids AS id MATCH (f) WHERE elementId(f) = id "
            "MATCH (t:Symbol)-[:CONTAINS]->(f) RETURN id, elementId(t) AS owner",
            ids=sorted(fields - found),
        )
        if owners:
            if _STORED not in messages:
                messages[_STORED] = await _stored_types(tx, repo_url, snapshot_id)
            found |= {row["id"] for row in owners if row["owner"] in messages[_STORED]}
        messages.update((field, field in found) for field in fields)
    files = set()
    for row in rows:
        if row["type"] in _IN_PROCESS and (
            row["target"] in home or row["type"] in (PASSES_VALUE, STORES_VALUE)
        ):
            files.add(nodes[row["target"]].get("file"))
            files.add(row["node"].get("file"))
    files = sorted(f for f in files - set(component_of) if f)
    if files:
        component_of.update(await _components(tx, files, repo_url, snapshot_id))
    homes = set()
    for row in rows:
        within = _home(row, nodes, home, component_of, messages)
        if within is not None:
            homes.add(within)
            homes.add(component_of.get(row["node"].get("file")))
    homes -= set(allowed) | {None}
    if homes:
        required = await _required_components(tx, repo_url, snapshot_id)
        for name in homes:
            if name in required:
                allowed[name] = {name, *required[name]}
        for name in homes - set(allowed):
            # No component declares it (a directory): no bound.
            allowed[name] = None


async def _required_components(tx, repo_url, snapshot_id):
    """Each component's name and the names of every component it requires,
    directly or through others: read once per snapshot
    (``snapshot_cached``), the closure made here."""

    async def read():
        rows = await _rows(
            tx,
            "MATCH (c:Component {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
            "OPTIONAL MATCH (c)-[:REQUIRES]->(d:Component) "
            "RETURN elementId(c) AS id, c.name AS name, "
            "collect(DISTINCT elementId(d)) AS required",
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        # Followed by component, not by name: two components may share one.
        name_of = {row["id"]: row["name"] for row in rows}
        direct = {row["id"]: row["required"] for row in rows}
        closed = {}
        for ident, name in name_of.items():
            seen, todo = set(), list(direct[ident])
            while todo:
                other = todo.pop()
                if other in seen:
                    continue
                seen.add(other)
                todo.extend(direct.get(other, ()))
            closed.setdefault(name, set()).update(
                name_of[o] for o in seen if name_of.get(o) is not None
            )
        return {name: frozenset(names) for name, names in closed.items()}

    return await snapshot_cached(tx, repo_url, snapshot_id, "required components", read)


def _in_process(row, within, component_of, allowed):
    """The component whose process holds the value at ``row``'s dependent,
    for an in-process hop (``_home``); False when the dependent is code
    that cannot run in that process (``_process_bounds``). Code of
    ``within`` or of a component it requires runs there; a component that
    requires ``within`` (an application implementing an interface a library
    declares) is the process when ``within`` is a library it uses."""
    if within is None or allowed.get(within) is None:
        return within
    component = component_of.get(row["node"].get("file"))
    if component is None or component in allowed[within]:
        return within
    if within in (allowed.get(component) or ()):
        return component
    return False


def _is_double(path):
    roles = source_roles(path)
    return "test" in roles or "mock" in roles


async def _observers(tx, nodes, parent, sinks, entries):
    """(quiet, doubles): the declarations that receive the changed value and
    only log, count or trace it (``observability``): every line they pass
    it out of the repository on uses such a library, and what they pass it
    to in the repository does the same; and the receivers that are test
    doubles (``test`` or ``mock`` source roles)."""
    receivers = {node for node, hop in parent.items() if hop[1] in _RECEIVED}
    doubles = {
        node
        for kind, _, node in entries
        if kind == "receives_value" and _is_double(nodes[node].get("file"))
    }
    observed = defaultdict(set)
    ids = sorted(node for node in receivers if sinks.get(node))
    for start in range(0, len(ids), 2000):
        for row in await _rows(tx, _PACKAGE_LINES, ids=ids[start : start + 2000]):
            if observability.purpose(row["ecosystem"], row["name"]):
                observed[row["id"]].update(row["lines"])
    children = defaultdict(list)
    for node, hop in parent.items():
        children[hop[0]].append(node)
    known = {}

    def observes(node):
        if node not in known:
            known[node] = False  # a cycle observes nothing
            out, below = sinks.get(node, set()), children.get(node, ())
            known[node] = bool(
                (out or below)
                and out <= observed.get(node, set())
                and all(n in receivers and observes(n) for n in below)
            )
        return known[node]

    quiet = {node for node in receivers if node not in doubles and observes(node)}
    return quiet, doubles - quiet


def _reached_through(left, parent):
    """``left`` and what the walk reached only through one of them: a
    declaration whose first hop leads back to a left-out node goes with it
    (a test calling a mock that receives the value)."""
    out = set(left)
    known = {}

    def through(node):
        seen = []
        while node not in known:
            if node in out:
                known[node] = True
                break
            hop = parent.get(node)
            if hop is None or hop[0] in seen or hop[0] == node:
                known[node] = False
                break
            seen.append(node)
            node = hop[0]
        for item in seen:
            known[item] = known[node]
        return known[node]

    return out | {node for node in parent if through(node)}


def _left_out(quiet, doubles, entries, nodes=None):
    """The line that names the receivers left out of the places, or None."""

    def named(group):
        names = sorted(
            {
                (nodes or {}).get(n, {}).get("name") or ""
                for n in group
            }
            - {""}
        )
        if not names:
            return ""
        more = f" +{len(names) - 4}" if len(names) > 4 else ""
        return f" ({', '.join(names[:4])}{more})"

    parts = []
    if quiet:
        parts.append(
            f"{len(quiet):,} declaration{'s' if len(quiet) != 1 else ''} that only "
            f"log, count or trace the changed value{named(quiet)}"
        )
    if doubles:
        parts.append(
            f"{len(doubles):,} test double{'s' if len(doubles) != 1 else ''} "
            f"(mocks and fakes) that receive it{named(doubles)}"
        )
    return (
        ("Also reached, left out of the places above: " + " and ".join(parts) + ".")
        if parts
        else None
    )


_DATA_READS = ("READS", "READS_COLUMN")


def _reads_changed_data(node, parent):
    """Whether ``node`` was reached because it, or a function it calls
    directly, reads data the change writes: what it then writes through
    its helpers carries the change on."""
    hop = parent.get(node)
    if hop is None:
        return False
    if hop[1] in _DATA_READS:
        return True
    if hop[1] == "CALLS":
        below = parent.get(hop[0])
        return below is not None and below[1] in _DATA_READS
    return False


# The hops a guarded walk takes past the subject's own users: the code
# that runs on the way to it, in this service and from others.
_GUARD_HOPS = (
    "CALLS",
    "DISPATCHES_TO",
    "REFERENCES_FUNCTION",
    "USES_FIXTURE",
    "USES_DEPENDENCY",
    "REQUESTS",
    "CONSUMES",
    "HANDLES",
    "PUBLISHES",
    RUNS,
)


class _Guard(dict):
    """The declarations a guarded walk does not walk past: {id: the guard
    or wrapper it calls}; ``names`` are the guard's, ``wrappers`` the check
    wrappers found."""

    def __init__(self, names, wrappers=()):
        super().__init__()
        self.names = names
        self.wrappers = list(wrappers)
        self.guards = set()
        self.unknown = []
        # {sibling check name: (the guard it shares a core with, the core)}
        self.family = {}


async def _guard_callers(tx, ids, repo_url, snapshot_id):
    """{caller id: name of what it calls} of the declarations that call
    one of ``ids``, directly or through an interface or base method that
    dispatches to it, or inject it as a FastAPI dependency. A function
    literal that calls it counts for the declarations that hold it (the
    function that returns or defines that closure) as well."""
    rows = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (g) WHERE elementId(g) = id "
        "OPTIONAL MATCH (i)-[:DISPATCHES_TO]->(g) "
        "WITH g, [g] + collect(i) AS targets UNWIND targets AS t "
        "MATCH (d)-[:CALLS|USES_DEPENDENCY]->(t) "
        "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
        "MATCH p = (o)-[:REFERENCES_FUNCTION*0..8]->(d) "
        "WHERE NOT o:File "
        "AND all(x IN relationships(p) WHERE x.rule_id = $literal_rule) "
        "RETURN DISTINCT elementId(o) AS id, g.name AS name "
        "ORDER BY id, name",
        ids=list(ids),
        literal_rule=LITERAL_VALUE,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    found = {}
    for row in rows:
        found.setdefault(row["id"], row["name"])
    return found


# The checks beside a guard that decide the same thing: a callee of the
# guard is part of its decision core when someone else calls it too but
# fewer declarations call it than call the guard (an inner check or the
# read of the permission or member data it decides on, not a helper used
# everywhere); another declaration outside tests that calls two or more
# of that core (one shared helper is not a decision) makes the same
# decision on the same data, so it guards it as well. Read
# from CALLS links only, in any language.
_GUARD_FAMILY = (
    "UNWIND $ids AS id MATCH (g) WHERE elementId(g) = id "
    "OPTIONAL MATCH (gu)-[:CALLS]->(g) "
    "WITH g, count(DISTINCT gu) AS users "
    "MATCH (g)-[:CALLS]->(c) "
    "WHERE c <> g AND c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "AND c.file_path IS NOT NULL AND NOT c:UnresolvedCall "
    "MATCH (cu)-[:CALLS]->(c) "
    "WITH g, users, c, count(DISTINCT cu) AS callers "
    "WHERE callers >= 2 AND callers < users "
    "WITH g, collect(DISTINCT c) AS called "
    # An implementation of a called interface method is the same callee.
    "WITH g, [c IN called WHERE NOT any(i IN called "
    "WHERE (i)-[:DISPATCHES_TO]->(c))] AS core WHERE size(core) > 0 "
    "UNWIND core AS c MATCH (c)-[:DISPATCHES_TO*0..1]->(x) "
    "MATCH (s)-[:CALLS]->(x) "
    "WHERE s <> g AND NOT elementId(s) IN $ids "
    "AND s.repo_url = $repo_url AND s.snapshot_id = $snapshot_id "
    "AND NOT s:File AND NOT (s)-[:CALLS]->(g) AND NOT (g)-[:CALLS]->(s) "
    "WITH g, core, s, collect(DISTINCT c.name) AS shared "
    "WHERE size(shared) >= 2 "
    "RETURN elementId(s) AS id, s.name AS name, s.file_path AS path, "
    "g.name AS guard, shared "
    "ORDER BY id, guard"
)


async def _guard_family(tx, ids, repo_url, snapshot_id):
    """{id: row} of the checks that share most of a guard's decision core
    (``_GUARD_FAMILY``), with the guard and the shared callees."""
    found = {}
    for row in await _rows(
        tx, _GUARD_FAMILY, ids=list(ids), repo_url=repo_url, snapshot_id=snapshot_id
    ):
        if not _is_test(row["path"] or ""):
            found.setdefault(row["id"], row)
    return found


async def _guard_decorated(tx, ids, repo_url, snapshot_id):
    """{declaration id: name of the check} of the declarations one of
    ``ids`` is applied to as a decorator (Python, TypeScript), called or
    named from the file or class that holds them: on a line of a
    declaration's head before its own line (a head that holds its
    decorators), or on a line of the holder's source written as a
    decorator (``@...``), which applies to the next declaration inside
    the holder. A decorated class passes the check to every declaration
    inside it."""
    rows = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (g) WHERE elementId(g) = id "
        "MATCH (c)-[r:CALLS|REFERENCES_FUNCTION|USES_DEPENDENCY]->(g) "
        "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
        "UNWIND coalesce(r.lines, [r.line]) AS l "
        "WITH DISTINCT g, c, coalesce(c.file_path, c.path) AS path, l "
        "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "path: path})-[:DEFINES]->(d) "
        "WHERE d <> c AND d.source_start_line IS NOT NULL "
        "AND d.start_line > l "
        "AND (l >= d.source_start_line OR (c.source_code IS NOT NULL "
        "AND d.start_line <= c.end_line AND trim(split(c.source_code, "
        "'\\n')[l - c.source_start_line]) STARTS WITH '@')) "
        "WITH g, f, l, d ORDER BY d.start_line "
        "WITH g, f, l, collect(d)[0] AS d "
        "OPTIONAL MATCH (f)-[:DEFINES]->(m) "
        "WHERE m <> d AND m.start_line > d.start_line "
        "AND m.start_line <= d.end_line "
        "WITH g, d, collect(m) AS inner "
        "UNWIND [d] + inner AS t "
        "RETURN DISTINCT elementId(t) AS id, '@' + g.name AS name "
        "ORDER BY id, name",
        ids=list(ids),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    found = {}
    for row in rows:
        found.setdefault(row["id"], row["name"])
    return found


async def _guard_wrapped(tx, ids, repo_url, snapshot_id):
    """{declaration id: name of the check} of the declarations passed as a
    value on the line where the same code calls or passes one of ``ids``:
    a handler wrapped by a check (Go's ``auth(handler)``) or registered
    beside a middleware check (``app.get(path, requireAuth, handler)``,
    ``r.Get(path, signedIn, handler)``)."""
    rows = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (g) WHERE elementId(g) = id "
        "MATCH (c)-[r:CALLS|REFERENCES_FUNCTION]->(g) "
        "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
        "UNWIND coalesce(r.lines, [r.line]) AS l "
        "WITH DISTINCT g, c, l "
        "MATCH (c)-[v:REFERENCES_FUNCTION]->(h) "
        "WHERE h <> g AND l IN coalesce(v.lines, [v.line]) "
        "RETURN DISTINCT elementId(h) AS id, g.name AS name "
        "ORDER BY id, name",
        ids=list(ids),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    found = {}
    for row in rows:
        found.setdefault(row["id"], row["name"])
    return found


async def _guard_middleware(tx, ids, repo_url, snapshot_id):
    """{handler id: name of the check} of the route handlers one of ``ids``
    runs before as middleware (the ``middleware`` a route reader stores on
    the HANDLES link: a router's Use, its groups', the route's own)."""
    rows = await _rows(
        tx,
        "MATCH (h)-[r:HANDLES]->() "
        "WHERE h.repo_url = $repo_url AND h.snapshot_id = $snapshot_id "
        "AND r.middleware IS NOT NULL "
        "UNWIND r.middleware AS name "
        "MATCH (m {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "qualified_name: name}) WHERE elementId(m) IN $ids "
        "RETURN DISTINCT elementId(h) AS id, m.name AS name ORDER BY id, name",
        ids=list(ids),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    found = {}
    for row in rows:
        found.setdefault(row["id"], "middleware " + row["name"])
    return found


async def _guard_applied(tx, ids, repo_url, snapshot_id):
    """The declarations ``ids`` are applied to without a call from their
    body: as decorators (``_guard_decorated``) or wrapping middleware
    (``_guard_wrapped``)."""
    found = await _guard_decorated(tx, ids, repo_url, snapshot_id)
    for id, name in (await _guard_wrapped(tx, ids, repo_url, snapshot_id)).items():
        found.setdefault(id, name)
    return found


_HANDLERS_AMONG = (
    "UNWIND $ids AS id MATCH (h) WHERE elementId(h) = id "
    "AND EXISTS { (h)-[:HANDLES|CONSUMES]->() } RETURN id"
)


async def _applied_to_handlers(tx, ids, repo_url, snapshot_id):
    """Whether the declarations ``ids`` are applied as a check: decorating
    code, run as route middleware, or wrapping (or registered beside) a
    route or message handler. A call on the line that only references
    some other function (a callback, a sort key) applies nothing."""
    if await _guard_decorated(tx, ids, repo_url, snapshot_id):
        return True
    if await _guard_middleware(tx, ids, repo_url, snapshot_id):
        return True
    wrapped = await _guard_wrapped(tx, ids, repo_url, snapshot_id)
    return bool(wrapped) and bool(await _rows(tx, _HANDLERS_AMONG, ids=sorted(wrapped)))


async def _guard_stops(
    tx,
    guard,
    subject,
    repo_url,
    snapshot_id,
    max_depth,
    max_nodes,
    exclude,
    failure,
):
    """The ``_Guard`` of guard subjects: the guards' declarations, their
    callers, and the callers of its check wrappers, the callers of the
    guard that the walk from ``subject`` (stopping at the guard's callers)
    does not reach: they check and return, so whoever calls them checks."""
    guards, unknown, first = {}, [], None
    for name in guard:
        try:
            _, found = await _seeds(tx, name, repo_url, snapshot_id)
        except ValueError as error:
            # One misnamed guard among several leaves the others' check
            # standing; it is named in the answer.
            first, found = first or error, {}
        own = {
            id: node
            for id, node in found.items()
            if not node.get("contract") and not node.get("file_node")
        }
        if not own:
            unknown.append(name)
            first = first or ValueError(f"guard {name} names no declaration")
        guards.update(own)
    if not guards:
        raise first
    names = sorted({node.get("name") or "" for node in guards.values()})
    family = await _guard_family(tx, sorted(guards), repo_url, snapshot_id)
    for id, row in family.items():
        guards.setdefault(id, {"name": row["name"]})
    callers = await _guard_callers(tx, sorted(guards), repo_url, snapshot_id)
    stops = _Guard(names)
    stops.update({id: node.get("name") for id, node in guards.items()})
    stops.guards = set(guards)
    stops.unknown = unknown
    stops.family = {
        row["name"]: (row["guard"], sorted(row["shared"])) for row in family.values()
    }
    for id, name in callers.items():
        stops.setdefault(id, name)
    for id, name in (
        await _guard_applied(tx, sorted(guards), repo_url, snapshot_id)
    ).items():
        stops.setdefault(id, name)
    reached, stopped = await _walk(
        tx,
        subject,
        repo_url,
        snapshot_id,
        max_depth,
        max_nodes,
        0,
        exclude,
        1,
        None,
        0,
        "entry_points",
        failure,
        stops,
        reached_only=True,
    )
    wrappers = sorted(c for c in callers if c not in stopped and c not in reached)
    for id, name in (await _guard_callers(tx, wrappers, repo_url, snapshot_id)).items():
        stops.setdefault(id, name)
    for id, name in (await _guard_applied(tx, wrappers, repo_url, snapshot_id)).items():
        stops.setdefault(id, name)
    stops.wrappers = wrappers
    for id, name in (
        await _guard_middleware(tx, sorted(stops), repo_url, snapshot_id)
    ).items():
        stops.setdefault(id, name)
    return stops


_SINK_LINES = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "OPTIONAL MATCH (n)-[c:CALLS|HAS_UNRESOLVED_CALL]->(d) "
    "WITH n, id, collect({line: c.line, value_from: c.value_from, "
    "name: d.name, unresolved: d:UnresolvedCall, use: c.result_use}) AS calls "
    "OPTIONAL MATCH (n)-[u:USES_PACKAGE]->(p:ExternalPackage) "
    "RETURN id, n.return_sources AS returns, calls, "
    "(EXISTS { (n)-[:HANDLES]->() }) AS handler, "
    "(EXISTS { (n)-[:READS|WRITES|READS_COLUMN|WRITES_COLUMN]->() }) AS data, "
    "collect({ecosystem: p.ecosystem, name: p.name, "
    "lines: coalesce(u.lines, [u.line])}) AS packages"
)
# How each way out is said: {hop: (verb, kind)}.
_OUT_VERBS = {
    RESPONDS_VALUE: ("answers {t} with it", "reply"),
    SENDS_VALUE: ("sends it in a request to {t}", "request"),
    "PUBLISHES": ("publishes it on {t}", "message"),
    "WRITES": ("writes it to {t}", "stored"),
    "WRITES_COLUMN": ("writes it to {t}", "stored"),
}
# Ways out listed in the answer, at most.
_OUT_SHOWN = 40


def _used_later(line, calls, returns):
    """Whether what the call on ``line`` gives is used again in the same
    declaration: another call's argument, or what it returns, takes a value
    from that line."""
    token = str(line)
    for call in calls:
        if call.get("line") == line:
            continue
        for entry in call.get("value_from") or ():
            if token in entry.split(":", 1)[-1].split(","):
                return True
    for entry in returns or ():
        if token in entry.split(":", 1)[-1].split(","):
            return True
    return False


# What a call's result does that keeps the value in the code: the caller
# returns it, passes it to another call or stores it in a field.
_KEPT_RESULT = ("returned", "passed", "stored")


# The packages the repository builds itself (go.mod module paths,
# package.json and pyproject names): a call into one is code of the
# repository, not a library the value leaves through.
_OWN_PACKAGES = (
    "MATCH (c:Component {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE c.kind IN $kinds AND c.name IS NOT NULL "
    "RETURN collect(DISTINCT c.name) AS names"
)


def _package_key(name):
    return re.sub(r"[-_.]+", "-", name.lower())


def _own_package(name, own):
    """Whether package ``name`` is one the repository builds, or a package
    inside one (a Go module's subpackage)."""
    key = _package_key(name)
    return any(key == o or key.startswith(o + "/") for o in own)


_PACKAGE_FILES = (
    "MATCH (p:ExternalPackage {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE p.name IN $names "
    "MATCH (s)-[:USES_PACKAGE]->(p) "
    "RETURN p.name AS name, "
    "collect(DISTINCT coalesce(s.file_path, s.path)) AS files"
)
# The share of the files using a library that are tests, from which it is a
# test library.
_TEST_LIBRARY_SHARE = 0.9


async def _test_libraries(tx, names, repo_url, snapshot_id):
    """The packages of ``names`` that the repository uses almost only from
    test files (``_TEST_LIBRARY_SHARE``): an assertion, mocking or test
    runner library, told by where the code uses it, not by its name."""
    found = set()
    for row in await _rows(
        tx,
        _PACKAGE_FILES,
        names=sorted(names),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    ):
        files = [f for f in row["files"] or () if f]
        tests = sum(1 for f in files if _test_support(f))
        if files and tests >= _TEST_LIBRARY_SHARE * len(files):
            found.add(row["name"])
    return found


async def _library_outlets(tx, sinks, exclude, nodes, holding, own=()):
    """(holder, where, line, handler, observed) for each line on which a
    declaration holding the value passes it to code outside the repository
    and keeps nothing of it: the value leaves through a library there. A call into a
    package the graph records (an ExternalPackage) counts when its result
    is not used again (``_used_later``, ``_KEPT_RESULT``); a call with no
    package (a standard library or built-in function) is left out: the graph
    does not say which it is, and most compute or print. Nor are the calls of
    data-access code (code that reads or writes a table): they are its
    datastore client's, and its writes are listed as such. ``where``: the
    packages; ``handler``: the holder handles a contract (a route);
    ``observed``: what the packages keep when they only log, count, trace
    or report errors (``observability``), else None."""
    found = []
    ids = sorted(
        node
        for node, lines in sinks.items()
        if lines
        and node in nodes
        and not (exclude and _test_support(nodes[node].get("file")))
    )
    for start in range(0, len(ids), 2000):
        for row in await _rows(tx, _SINK_LINES, ids=ids[start : start + 2000]):
            if row["data"]:
                # Data-access code: the library it hands values to is its
                # datastore's client, and what it writes there is a way out
                # of its own (WRITES).
                continue
            calls = [c for c in row["calls"] if c.get("line") is not None]
            reads = holding.get(row["id"], ((), ()))[1]
            for line in sorted(sinks[row["id"]]):
                uses = {
                    c.get("use")
                    for c in calls
                    if c.get("line") == line and c.get("unresolved")
                }
                if (
                    line in reads
                    or uses & set(_KEPT_RESULT)
                    or _used_later(line, calls, row["returns"])
                ):
                    # The call that reads the value, or one whose result
                    # carries it on.
                    continue
                packages = sorted(
                    {
                        (p.get("ecosystem") or "", p["name"])
                        for p in row["packages"]
                        if p.get("name")
                        and line in (p.get("lines") or ())
                        and not _own_package(p["name"], own)
                    }
                )
                # Logs, metrics, traces and error reports keep what they are
                # given outside the code too: listed as such.
                # A line can call an observability library and another one;
                # then it is not only observed (purpose None for the other).
                purposes = {
                    observability.purpose(ecosystem, name)
                    for ecosystem, name in packages
                }
                observed = (
                    ", ".join(sorted(purposes))
                    if packages and None not in purposes
                    else None
                )
                if not packages:
                    # A standard library or built-in call: the graph does not
                    # say which, and most only compute or print.
                    continue
                found.append(
                    (
                        row["id"],
                        tuple(name for _, name in packages),
                        line,
                        row["handler"],
                        observed,
                    )
                )
    return found


_CALLERS_OF = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    "OPTIONAL MATCH (c)-[:CALLS|DISPATCHES_TO|REFERENCES_FUNCTION|USES_DEPENDENCY]->(n) "
    "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id AND c <> n "
    "WITH n, id, collect(DISTINCT [elementId(c), coalesce(c.file_path, c.path)]) "
    "AS callers "
    "RETURN id, callers, (EXISTS { (n)-[:HANDLES|CONSUMES]->() }) AS entry"
)


async def _open(tx, reached, stops, exclude, repo_url, snapshot_id, holders=()):
    """(open, tested) for a guarded walk (``reached``). ``open``: the
    declarations that run without the guard: an entry point (code nothing
    calls, a handler, a consumer), code a caller outside the walk and the
    guard runs, or code an open one calls. Code every caller of which calls
    the guard runs only after it. ``tested`` (when ``exclude``): the
    declarations of ``reached`` and ``holders`` that only tests run: every
    caller is test code or itself only run by tests (shared test helpers
    outside test files). They are neither entry points nor callers that
    open the code they call."""
    callers, every, entry = {}, {}, set()
    ids = sorted(set(reached) | set(holders))
    for start in range(0, len(ids), 2000):
        for row in await _rows(
            tx,
            _CALLERS_OF,
            ids=ids[start : start + 2000],
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        ):
            every[row["id"]] = [(c, path) for c, path in row["callers"] if c]
            callers[row["id"]] = [
                c for c, path in every[row["id"]] if not (exclude and _is_test(path))
            ]
            if row["entry"]:
                entry.add(row["id"])
    tested = set()
    if exclude:
        changed = True
        while changed:
            changed = False
            for node, found in every.items():
                if (
                    node not in tested
                    and node not in entry
                    and found
                    and all(_is_test(path) or c in tested for c, path in found)
                ):
                    tested.add(node)
                    changed = True
    open_ = {
        node
        for node, found in callers.items()
        if node in reached
        and node not in tested
        and (
            node in entry
            or not found
            or any(
                c not in reached and c not in stops and c not in tested for c in found
            )
        )
    }
    calls = defaultdict(set)
    for node, found in callers.items():
        for c in found:
            if c in reached and node in reached:
                calls[c].add(node)
    work = list(open_)
    while work:
        for node in calls.get(work.pop(), ()):
            if node not in open_:
                open_.add(node)
                work.append(node)
    return open_, tested


def _test_support(path):
    """Test code, or a mock or fake standing in for real code in tests."""
    roles = source_roles(path)
    return "test" in roles or "mock" in roles


def _way(ways, holder, kind, verb, name, line):
    """Adds where ``holder`` hands the value out (``name``, on ``line``) to
    its way of that ``kind``: one line per declaration and kind."""
    names, first = ways.get((holder, kind, verb), ([], None))
    if name not in names:
        names.append(name)
    if isinstance(line, int) and (first is None or line < first):
        first = line
    ways[(holder, kind, verb)] = (names, first)


def _names(names, shown=3):
    """``a, b, c and 2 more``."""
    names = sorted(names)
    if len(names) <= shown:
        return " and ".join(
            [", ".join(names[:-1]), names[-1]] if len(names) > 1 else names
        )
    return ", ".join(names[:shown]) + f" and {len(names) - shown} more"


def _data_chain(node, parent):
    """``node`` and the code it got the value from, back to the read."""
    chain, seen = [], set()
    while node is not None and node not in seen:
        chain.append(node)
        seen.add(node)
        hop = parent.get(node)
        node = hop[0] if hop else None
    return chain


# The packages a route is served through: those its own place (where the
# route is declared or registered) uses, for its handler (the declaration
# that HANDLES it, or a function literal registered for it in the
# registering call). A handler's call into one of them
# answers the route (``res.json(x)``, ``c.JSON(200, x)``); a call into any
# other package sends the value somewhere else.
_SERVING = (
    "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
    # The handler, or what registers it on the route's line (a module
    # passing a function literal to ``app.get``).
    "OPTIONAL MATCH (r)-[:REFERENCES_FUNCTION]->(n) "
    "WITH id, n, collect(DISTINCT r) + [n] AS holders "
    "UNWIND holders AS r "
    "MATCH (r)-[h:HANDLES]->(c) "
    "WHERE r = n OR EXISTS { (r)-[f:REFERENCES_FUNCTION]->(n) "
    "WHERE h.line <= f.line <= coalesce(h.end_line, h.line) } "
    "MATCH (x)-[u:USES_PACKAGE]->(p:ExternalPackage) "
    "WHERE x.repo_url = $repo_url AND x.snapshot_id = $snapshot_id "
    "AND coalesce(x.file_path, x.path) = c.file_path "
    "AND any(l IN coalesce(u.lines, [u.line]) WHERE l IN [c.line, h.line]) "
    "RETURN id, collect(DISTINCT p.name) AS packages"
)


async def _answering_packages(tx, ids, repo_url, snapshot_id):
    """{route handler: the packages its routes are served through}, for the
    ``ids`` that handle a contract."""
    found = {}
    ids = sorted(ids)
    for start in range(0, len(ids), 2000):
        for row in await _rows(
            tx,
            _SERVING,
            ids=ids[start : start + 2000],
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        ):
            found[row["id"]] = set(row["packages"])
    return found


# Calls between declarations of a walk, to tell which carry the value.
# Every call a declaration makes, read per node and kept (``_memo_rows``):
# the walk's own set is matched here, so the same node's calls serve every
# walk that reaches it.
_CALLS_OUT = (
    "UNWIND $ids AS id MATCH (a) WHERE elementId(a) = id "
    "MATCH (a)-[c:CALLS]->(b) WHERE a <> b "
    "RETURN id AS caller, elementId(b) AS callee, c.line AS line"
)


async def _value_sources_among(tx, ids, parent, holding):
    """{declaration: the declarations of the walk it takes the value from}:
    the one the walk reached it from, a caller that passes it the value (on
    a line the caller holds it on) and a callee whose return it reads (on a
    line it reads the value on). A declaration reached by several paths
    takes it from each."""
    found = defaultdict(set)
    for node, hop in parent.items():
        if hop and hop[0] is not None:
            found[node].add(hop[0])
    among = set(ids)
    ids = sorted(ids)
    for start in range(0, len(ids), 2000):
        for row in await _rows(tx, _CALLS_OUT, ids=ids[start : start + 2000]):
            caller, callee, line = row["caller"], row["callee"], row["line"]
            if callee not in among:
                continue
            carries, reads = holding.get(caller, ((), ()))
            if line in carries:
                found[callee].add(caller)
            if line in reads:
                found[caller].add(callee)
    return found


async def _goes_out(
    tx, stops, trace, guarded, exclude, repo_url, snapshot_id, found=None
):
    """Where the data the subject holds goes after it is read: the ways out
    of the code (``_OUTLETS``: replies, requests, messages, other tables;
    and values handed to a library, ``_library_outlets``) of every
    declaration the unguarded walk from the subject (``trace``) finds
    holding it, and for each whether it runs only after the guard
    (``stops``): the nearest code on the way from the read that the guarded
    walk (``guarded``) met calls the guard, or runs only from code that
    does (``_open``). A reply after the check answers the caller the check
    asked about, so it is counted; every other way out reaches someone the
    check did not ask about, or skips the check, so it is listed. Each
    listed way is also appended to ``found`` (when given) as a dict: the
    holding declaration's ``node`` id, ``file``, ``line``, ``name``, what it
    does with the value (``said``) and the check it runs after (``after``,
    None when it skips it)."""
    parent, nodes = trace.get("parent") or {}, trace.get("nodes") or {}
    holding = trace.get("holding") or {}
    reached = {
        node
        for node, info in (guarded.get("nodes") or {}).items()
        if not info.get("contract") and not info.get("file_node")
    }
    open_, tested = await _open(
        tx, reached, stops, exclude, repo_url, snapshot_id, holders=nodes
    )
    # Code that holds the value without the check on some way from the
    # read: every way counts, not only the one the walk took first, so a
    # helper a checked handler and an unchecked job both hand the value to
    # holds it unchecked.
    own = set(trace.get("seeds") or ())
    sources = await _value_sources_among(tx, set(nodes), parent, holding)
    unchecked = set()
    changed = True
    while changed:
        changed = False
        for node in nodes:
            if node in unchecked or node in stops or node in tested:
                continue
            if node in reached:
                free = node in open_
            else:
                free = node in own or any(s in unchecked for s in sources[node])
            if free:
                unchecked.add(node)
                changed = True

    def checked(node):
        """None when ``node`` may hold the value without the check; else
        what checks it on the way the walk reached it."""
        if node in unchecked:
            return None
        seen = set()
        while node is not None and node not in seen:
            if node in stops:
                return stops.get(node) or "the guard"
            if node in reached and node not in open_:
                return "callers that check"
            seen.add(node)
            hop = parent.get(node)
            node = hop[0] if hop else None
        return "the guard"

    ways = {}
    taken = set()

    def first_hand(node):
        # Code holding the value read from the subject itself: not through
        # another table it was written to or a request it was sent in, whose
        # ways out are where it left.
        return not any(
            (nodes.get(n) or {}).get("contract") and n not in own
            for n in _data_chain(node, parent)
        )

    named = {
        info.get("qualified_name") + "::"
        for info in (trace.get("seeds") or {}).values()
        if info.get("qualified_name")
    }
    for hop, holder, where, line in trace.get("outlets") or ():
        info = nodes.get(holder) or {}
        if (
            not info
            or (exclude and (_test_support(info.get("file")) or holder in tested))
            or not first_hand(holder)
        ):
            continue
        if where in own or any(
            ((nodes.get(where) or {}).get("qualified_name") or "").startswith(prefix)
            for prefix in named
        ):
            # Written back where it was read: it does not leave.
            continue
        verb, kind = _OUT_VERBS[hop]
        target = nodes.get(where) or {}
        name = target.get("name") or target.get("qualified_name") or "?"
        _way(ways, holder, kind, verb, name, line)
        taken.add((holder, line))
    own_packages = {
        _package_key(name)
        for row in await _rows(
            tx,
            _OWN_PACKAGES,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
            kinds=sorted(PACKAGE_KINDS),
        )
        for name in row["names"] or ()
    }
    handed = [
        found
        for found in await _library_outlets(
            tx, trace.get("sinks") or {}, exclude, nodes, holding, own_packages
        )
        if (found[0], found[2]) not in taken
        and first_hand(found[0])
        and not (exclude and found[0] in tested)
    ]
    if exclude and handed:
        # A library almost only tests use (an assertion or mocking library)
        # is no way out: code handing it the value is test support, whatever
        # file it sits in.
        testing = await _test_libraries(
            tx,
            {p for _, packages, *_ in handed for p in packages},
            repo_url,
            snapshot_id,
        )
        handed = [
            (holder, kept, line, handler, observed)
            for holder, packages, line, handler, observed in handed
            for kept in [tuple(p for p in packages if p not in testing)]
            if kept
        ]
    answering = await _answering_packages(
        tx,
        {n for holder, *_ in handed for n in _data_chain(holder, parent)},
        repo_url,
        snapshot_id,
    )
    for holder, packages, line, _, observed in handed:
        where = ", ".join(packages)
        if observed:
            # A log line, a metric, a trace or an error report: it leaves
            # the code for whoever reads those, checked or not.
            _way(
                ways,
                holder,
                "observability",
                f"writes it to {observed} through {{t}}",
                where,
                line,
            )
            continue
        # A route handler, or a helper it hands the value to, that hands it
        # to the package the route is served through answers the route; a
        # call into any other package (an HTTP client, a mailer) sends it
        # elsewhere.
        reply = any(
            set(packages) <= answering.get(n, set())
            for n in _data_chain(holder, parent)
        )
        _way(
            ways,
            holder,
            "reply" if reply else "library",
            "answers a request with it through {t}" if reply else "passes it to {t}",
            where,
            line,
        )
    for holder, kind, verb in list(ways):
        if (
            kind == "reply"
            and verb.startswith("answers a request")
            and any(h == holder and k == "reply" and v != verb for h, k, v in ways)
        ):
            # Its route's answer is listed already.
            del ways[(holder, kind, verb)]
    listed, replies = [], 0
    ends = {
        row["id"]: row["end"]
        for row in await _rows(
            tx,
            "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
            "RETURN id, n.end_line AS end",
            ids=sorted({holder for holder, *_ in ways}),
        )
    }
    for (holder, kind, verb), (names, line) in ways.items():
        said = verb.format(t=_names(names))
        check = checked(holder)
        if check is not None and kind == "reply":
            replies += 1
            continue
        info = nodes[holder]
        start, end = info.get("start_line"), ends.get(holder)
        # A way out on a line of another file (a route's reply, written where
        # the route is registered) is placed at the declaration.
        inside = (
            isinstance(line, int)
            and isinstance(start, int)
            and isinstance(end, int)
            and start <= line <= end
        )
        at = line if inside else start
        if found is not None:
            found.append(
                {
                    "node": holder,
                    "file": info.get("file"),
                    "line": at,
                    "name": info.get("name"),
                    "said": said,
                    "after": check,
                    "kind": kind,
                }
            )
        listed.append(
            (
                check is not None,
                kind == "observability",
                info.get("file") or "",
                at or 0,
                f"{info.get('file')}:{at} {info.get('name')}: {said}"
                + (f" (after {check})" if check else " (no check on the way)"),
            )
        )
    listed.sort()
    skipping = sum(1 for after, *_ in listed if not after)
    observed = sum(1 for _, logged, *_ in listed if logged)
    answer = {
        "says": (
            f"Where the data goes once read: {len(ways):,} ways out of the "
            f"code holding it, one line per declaration and kind. "
            f"{skipping:,} skip the check, "
            f"{len(listed) - skipping:,} reach someone after the check "
            "(a message, a request, another table, a library), and "
            f"{replies:,} replies after the check answer the caller it "
            "asked about (counted, not listed). A way out is where code "
            "holding the value answers a request with it (returns it or "
            "writes it to the response it was handed), sends it, publishes "
            "it, writes it to another table, or passes it to a library whose "
            f"result it does not use again. {observed:,} of the listed ways "
            "write it to logs, metrics, traces or error reports through "
            "such a library, listed after the others of their kind; "
            "standard-library logging is not seen."
        ),
        "ways_out": [text for *_, text in listed[:_OUT_SHOWN]],
    }
    if len(listed) > _OUT_SHOWN:
        answer["more"] = f"{len(listed) - _OUT_SHOWN:,} more ways out not shown"
    return answer


def _guard_answer(stops, stopped, subject):
    """What a guarded walk left out: the guarded declarations it met."""
    met = sorted(
        f"{node.get('file')}:{node.get('start_line')} {node.get('name')} "
        f"(calls {stops.get(id) or 'the guard'})"
        for id, (_, node) in stopped.items()
        if id not in stops.guards
    )
    names = ", ".join(stops.names)
    answer = {
        "guard": stops.names,
        "says": (
            f"Only paths that skip {names} are walked: {len(met)} declarations "
            f"on the way call it (or one of {len(stops.wrappers)} check "
            "wrappers that call it) and are not walked past. Every place "
            f"listed reaches {subject} without passing through the check. "
            "The order of calls inside a declaration is not read: one that "
            "calls the guard anywhere counts as guarding all it calls. A "
            "check applied as a decorator (@check) guards what it decorates; "
            "one called or passed on the line where a handler is passed "
            "(check(handler), get(path, check, handler)) guards that handler. "
            "Middleware a route reader ties to the route (a router's Use, its "
            "groups', the route's own) guards the route's handler."
        ),
        "guarded_declarations": len(met),
        "guarded_examples": met[:12],
    }
    if stops.family:
        answer["same_check"] = [
            f"{name} decides as {guard} does: both call {', '.join(shared)}"
            for name, (guard, shared) in sorted(stops.family.items())
        ]
        answer["says"] += (
            " Checks that call two or more of what the guard decides with (the "
            "callees fewer declarations use than use the guard) make the same "
            "decision: they are part of the check (same_check), and code "
            "calling them is guarded too."
        )
    if len(met) > 12:
        # Every guarded declaration, by file: each runs the check, so each
        # is where a change to what the check decides lands.
        by_file = defaultdict(list)
        for id, (_, node) in stopped.items():
            if id not in stops.guards:
                by_file[node.get("file")].append(
                    f"{node.get('name')}:{node.get('start_line')}"
                )
        answer["guarded_by_file"] = {
            file: ", ".join(sorted(names)) for file, names in sorted(by_file.items())
        }
        answer.pop("guarded_examples")
    if stops.unknown:
        answer["guard_not_found"] = (
            f"{', '.join(stops.unknown)} names no declaration in this snapshot"
            " and is not part of the check."
        )
    return answer


async def _walk(
    tx,
    subject,
    repo_url,
    snapshot_id,
    max_depth,
    max_nodes,
    max_entries,
    exclude,
    max_groups,
    group,
    offset,
    view="entry_points",
    failure=None,
    stops=None,
    reached_only=False,
    trace=None,
):
    root, seeds = await _seeds(tx, subject, repo_url, snapshot_id)
    if failure is None:
        failure = _fails_by_default(root)
    # Guarded declarations met (``stops``): each with the one it was
    # reached from, not walked past.
    stopped = {}
    nodes = dict(seeds)
    if trace is not None:
        # What the answer reached, for its text search (``_text_search``):
        # ``nodes`` loses what the answer drops as it goes.
        trace.update(root=root, seeds=seeds, nodes=nodes)
    # A declaration (or a file) that changes changes what it produces: what
    # it and the declarations it calls write, publish and set, whose
    # readers and consumers depend on it though they never call it. They
    # are its first hops, as if it wrote them itself.
    produced = []
    # A guarded walk asks what reaches the subject, not what reads its
    # output.
    if not root.get("contract") and stops is None:
        (first,) = [id for id, node in seeds.items() if node is root][:1] or [None]
        own = {
            id
            for id, node in seeds.items()
            if not node.get("contract") and not node.get("file_node")
        }
        if first is not None and own:
            produced = [
                {
                    "target": first,
                    "dependent": row["id"],
                    "type": row["kind"],
                    "line": None,
                    "evidence": None,
                    "caught": None,
                    "handling": None,
                    "result_use": None,
                    "node": row["node"],
                }
                for row in await _outputs(
                    tx,
                    own,
                    dict(
                        repo_url=repo_url,
                        snapshot_id=snapshot_id,
                        contract_kinds=_CONTRACT_KINDS,
                    ),
                )
                if row["id"] not in seeds
            ]
    # How each reached node was first reached: (the node it depends on, the
    # edge type, its line, its evidence, whether the call is caught, what
    # the catch does).
    parent = {}
    # Walking a failure: callers that handle the error and carry on, held
    # back until everything the failure reaches otherwise is walked; what
    # only they lead to (``behind``: the node to the catch it is behind) sees
    # their fallback, not the failure.
    held = []
    behind = {}
    walking_behind = False
    # Reached across data (a reader of what the change writes or sends): a
    # failure leaves it stale or missing data, not an error, so its catches
    # do not hold the walk.
    crossed = set()
    depth = {node: 0 for node in seeds}
    called = set()
    # Declarations a value hop leaves: they pass the value on.
    passed_on = set()
    received = {}
    # A changed function returns a changed value: a caller taking its
    # result holds that value from the call on (``_returning``).
    carriers = {
        row["id"]: set(range(row["start"], row["end"] + 1))
        for row in await _rows(
            tx,
            _FUNCTION_SPANS,
            ids=sorted(
                id for id, node in seeds.items() if node.get("kind") in _FUNCTION_KINDS
            ),
        )
        if isinstance(row["start"], int) and isinstance(row["end"], int)
    }
    # Code reached as code depending on the changed code (a caller, a
    # contract's client), not only as code receiving its value: its own
    # dependents change with it, even where a value hop reached it first.
    plainly = set(seeds)
    sinks = {}
    responding, fielded = set(), set()
    # Where the value leaves the code the walk holds it in (``_OUTLETS``):
    # (kind, holder, where it goes, line).
    outlets = []
    # {node: (the lines it holds the value on, the lines it reads it on)}.
    holding = {}
    # What callees store into objects their callers handed them, and the
    # fields only their own type's code reads the value from
    # (``_value_rows``).
    value_state = {"filled": {}, "fill_params": {}, "own": {}}
    if trace is not None:
        trace.update(parent=parent, sinks=sinks, outlets=outlets, holding=holding)
    # The component whose process holds the changed value in memory, for
    # the declarations and fields it reached in process (``_IN_PROCESS``):
    # code that cannot run in that process (a component it does not
    # require) handles other values.
    home, component_of, allowed, messages = {}, {}, {}, {}
    handles = defaultdict(list)
    # Declarations a value hop reached again after a plain one.
    upgraded = set()
    # The contracts a client sends something taken from a changed response
    # to (``resent``), and their handlers (``resent_ends``): reached, not
    # walked on (see the SENDS_VALUE hop below).
    resent, resent_ends = set(), set()
    # What holds a protobuf message as the value, whole: a generated
    # message's getter, its callers, and what they pass the message to.
    whole = set()
    frontier = sorted(seeds)
    invoked = set()
    # What passes each function on as a value, and the code that calls a
    # function only through a value it holds (a field, a parameter, a
    # variable: ``h.HandleFunc(c, w, r)``) with the function it runs.
    passers = defaultdict(set)
    through_value = {}
    # Code reached only through messages it handles in a part of its code
    # (a consume site's ``scope``): the (first, last) lines of those parts.
    scopes = {}
    stopped_passers, running = set(), []
    # Helpers reached through a request or consume site whose endpoint
    # their callers' arguments give: the calls that give it.
    folded = {}
    level = 0
    cut = 0
    capped = False
    cut_frontier = []
    while True:
        if not (frontier and level < max_depth):
            if not walking_behind and frontier and not capped:
                cut_frontier = frontier
            if not held or walking_behind or capped:
                break
            # Then what only the handled calls lead to.
            walking_behind = True
            frontier, held, level = sorted(set(held)), [], 0
            continue
        level += 1
        # A guarded walk records each guarded dependent it meets.
        seen = list(depth) if stops is None else []
        rows = []
        for start in range(0, len(frontier), 2000):
            rows += await _rows(
                tx,
                _STEP,
                frontier=frontier[start : start + 2000],
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                contract_kinds=_CONTRACT_KINDS,
                literal_rule=LITERAL_VALUE,
            )
        # Dependents already reached are not met again going backward (the
        # step reads every dependent; the walk drops those it has).
        reached = set(seen)
        rows = [
            r for r in rows if not (r.get("backward") and r["dependent"] in reached)
        ]
        if level == 1 and not walking_behind:
            rows += produced
        rows += await _value_rows(
            tx,
            frontier,
            parent,
            depth,
            received,
            carriers,
            sinks,
            responding,
            fielded,
            dict(
                repo_url=repo_url,
                snapshot_id=snapshot_id,
                contract_kinds=_CONTRACT_KINDS,
            ),
            whole,
            holding,
            value_state,
        )
        if stops is None:
            rows += await _kept_rows(
                tx,
                frontier,
                dict(repo_url=repo_url, snapshot_id=snapshot_id),
            )
        # By name, not by database id: a dependent reached from two nodes at
        # once (a table and its column) is reached the same way every time.
        rows.sort(
            key=lambda row: (
                nodes[row["target"]].get("qualified_name") or "",
                row["node"].get("qualified_name") or "",
                row["type"],
                row["line"] if isinstance(row["line"], int) else -1,
            )
        )
        # Clients that get the value back from their request and return it:
        # every caller taking their result gets it, as a changed function's
        # callers do. (A function the value is passed to returns it only to
        # the caller that passed it.)
        handing_back = await _returning(
            tx,
            {
                node
                for node in frontier
                if parent.get(node, (None, None))[1] == RECEIVES_RESPONSE
                and carriers.get(node)
            },
            carriers,
            {},
        )
        found = []
        batch = rows
        while True:
            unrelated = await _publish_sources(tx, batch, parent, nodes, depth)
            await _process_bounds(
                tx,
                batch,
                nodes,
                home,
                component_of,
                allowed,
                messages,
                repo_url,
                snapshot_id,
            )
            # What code of the graph calls: its invoker is known (a
            # dispatcher calling the handler it holds), so what passes it as
            # a value (a route registration) only stores it.
            invoked.update(row["target"] for row in batch if row["type"] == "CALLS")
            entered = await _folded_via(
                tx, _folded_sites(batch, depth), repo_url, snapshot_id
            )
            for row in batch:
                target, dependent = row["target"], row["dependent"]
                if not _from_folded_call(row, folded):
                    # A shared helper (a fetch wrapper) sends to this
                    # endpoint only from the calls that give its address:
                    # its other callers request other endpoints. It is
                    # called all the same: no entry point.
                    called.add(target)
                    continue
                if row["type"] == "PUBLISHES":
                    handled = scopes.get(target) and any(
                        first <= row["line"] <= last for first, last in scopes[target]
                    )
                    if id(row) in unrelated and not handled:
                        continue
                    if (
                        scopes.get(target)
                        and not handled
                        and parent.get(target, (None, None))[1] not in _DEPENDS_ON
                    ):
                        # Reached through the messages it handles in parts
                        # of its code (a reducer's cases): what it publishes
                        # in those parts.
                        continue
                if row["type"] == "REFERENCES_FUNCTION":
                    passers[target].add(dependent)
                if target in through_value and not (
                    row["type"] in _CALL_HOPS
                    and dependent in passers[through_value[target]]
                ):
                    # Code running the changed function through a value it
                    # holds runs whatever value it was given: its own
                    # callers and effects do not change with this one, only
                    # the callers that give it the function.
                    continue
                within = _in_process(
                    row,
                    _home(row, nodes, home, component_of, messages),
                    component_of,
                    allowed,
                )
                if within is False:
                    continue
                if (
                    parent.get(target, (None, None))[1] in VALUE_HOPS
                    and row["type"]
                    not in VALUE_HOPS + _VALUE_ONWARD + (STORES_VALUE, FILLS_VALUE)
                    and target not in plainly
                    and not (
                        row["type"] == "CALLS"
                        and target in handing_back
                        and row.get("result_use") not in (None, "dropped")
                    )
                ):
                    # What receives the value changes with it; its callers, a
                    # contract's other clients, do not.
                    continue
                if target in resent_ends or (
                    target in resent and row["type"] != RECEIVES_VALUE
                ):
                    continue
                second = row["type"] == SENDS_VALUE and _got_back(
                    target, parent
                ) not in (None, dependent)
                # A client that got the changed value back in a response and
                # sends something of it in another request makes a second
                # request of its own. Its contract's handlers receive what
                # was taken from the response (an id, a token, a page) and
                # must accept its new form, so they are reached; what they
                # go on to do handles requests of their kind, not the
                # changed response, so they are not walked on.
                if parent.get(target, (None, None))[1] == STORES_VALUE and row[
                    "type"
                ] not in ("READS_FIELD", SAME_FIELD):
                    # A field that holds the changed value: its readers read it.
                    continue
                if (
                    row["type"] == "READS_FIELD"
                    and parent.get(target, (None, None))[1] == STORES_VALUE
                    and value_state["own"].get(target)
                    and not _same_owner(nodes.get(target) or {}, row["node"])
                ):
                    # Only code that set it on its own object holds it: the
                    # field's own type's code reads that object's field.
                    continue
                reached = parent.get(target, (None, None))[1]
                if reached in (COPIED_FROM, COPIED_TO) and row["type"] not in (
                    "READS_FIELD",
                    reached,
                ):
                    # A field holding the datum: its readers read it, and it
                    # goes on the way it came (a copy's source's own source).
                    continue
                if row["type"] == COPIED_FROM and reached not in (None, COPIED_FROM):
                    # Only the changed field, or a source reached from it, leads
                    # back to where its value is copied from.
                    continue
                if row["type"] == COPIED_TO and reached == COPIED_FROM:
                    # A copy's source's other copies do not change with it.
                    continue
                if row["type"] == "RAISES" and depth.get(target) != 0:
                    # Only the changed code's own raises: a caller's other error
                    # codes do not change with it.
                    continue
                if row["type"] == WRITES_VIA and (
                    not _reads_changed_data(target, parent)
                    or _is_test(nodes[target].get("file"))
                ):
                    # A test's writes set up its own data.
                    continue
                if row["type"] == "READS_ENV" and depth.get(target) != 0:
                    if parent.get(target, (None, None))[1] != "SETS_ENV":
                        # A variable reached from the service its value names
                        # leads to its readers through the clients it addresses
                        # (ADDRESSED_BY); its readers change with the variable
                        # itself, or with the code that sets it.
                        continue
                if row["type"] in VALUE_HOPS + (
                    STORES_VALUE,
                    SAME_FIELD,
                    COPIED_FROM,
                    COPIED_TO,
                ):
                    passed_on.add(target)
                elif row["type"] in FORWARD or row["type"] in (
                    RUNS,
                    WRITES_VIA,
                    "SETS_ENV",
                ):
                    if row["type"] == "HANDLES" and row["node"].get("contract_kind"):
                        handles[target].append(row["node"])
                elif not _is_test(row["node"].get("file")) or _is_test(
                    nodes[target].get("file")
                ):
                    # Called only by tests, production code is still run from
                    # outside the graph (a job, a framework callback): an entry
                    # point beside the tests.
                    called.add(target)
                if row["type"] in _OUTLETS and (
                    row["type"] in VALUE_HOPS
                    or row["line"] in holding.get(target, ((),))[0]
                ):
                    outlets.append((row["type"], target, dependent, row["line"]))
                if (
                    stops is not None
                    and target not in seeds
                    and row["type"] not in _GUARD_HOPS
                ):
                    # A guarded walk follows the code that reaches the subject:
                    # what reads data the reaching code writes, or receives a
                    # value from it, does not reach the subject.
                    continue
                if stops is not None and dependent in stops and dependent not in seeds:
                    if not (exclude and _is_test(row["node"].get("file"))):
                        # Tests left out are not counted as guarded either.
                        stopped.setdefault(dependent, (target, row["node"]))
                    continue
                if target in plainly and row["type"] not in VALUE_HOPS + (
                    STORES_VALUE,
                    FILLS_VALUE,
                ):
                    plainly.add(dependent)
                if dependent in depth and row["type"] == FILLS_VALUE:
                    # Code reached before holds the value now in what it
                    # handed the callee: its value hops are walked again.
                    if dependent not in seeds:
                        found.append(dependent)
                    continue
                if dependent in depth:
                    if dependent not in seeds and (
                        scopes.get(dependent)
                        or parent.get(dependent, (None, None))[1] in _DEPENDS_ON
                    ):
                        # Reached again through another message it handles:
                        # what it publishes there is reached too.
                        more = _scope(row)
                        if more is None and row["type"] == "CONSUMES":
                            # A message it handles as a whole: all of it.
                            more = (0, _ALL_LINES)
                        if more is not None and more not in scopes.setdefault(
                            dependent, []
                        ):
                            scopes[dependent].append(more)
                            found.append(dependent)
                    if _takes_value(row, dependent, target, parent, received, upgraded):
                        # Reached before only as code depending on code (a
                        # caller): it receives the changed value too, so its
                        # value hops are walked from here.
                        upgraded.add(dependent)
                        if second:
                            resent.add(dependent)
                        elif target in resent:
                            resent_ends.add(dependent)
                        if target in whole:
                            whole.add(dependent)
                        received[dependent] = set(row.get("received") or ())
                        parent[dependent] = (
                            target,
                            row["type"],
                            row["line"],
                            row["evidence"],
                            row["caught"],
                            row.get("handling"),
                            row.get("result_use"),
                        )
                        found.append(dependent)
                    continue
                if exclude and _is_test(row["node"].get("file")):
                    continue
                if len(depth) >= max_nodes:
                    capped = True
                    break
                depth[dependent] = depth[target] + 1
                nodes[dependent] = row["node"]
                if second:
                    resent.add(dependent)
                elif target in resent:
                    resent_ends.add(dependent)
                if row["type"] in _FOLDED_HOPS and dependent in entered:
                    folded[dependent] = entered[dependent]
                elif (
                    row["type"] == "CALLS"
                    and target in folded
                    and dependent in folded[target][1]
                ):
                    # A helper passing the calls' address on: its own
                    # callers are the same calls.
                    folded[dependent] = folded[target]
                if _scope(row) is not None:
                    scopes[dependent] = [_scope(row)]
                if row["type"] == SAME_FIELD or (
                    target in whole and row["type"] in _WHOLE_HOPS
                ):
                    whole.add(dependent)
                if within is not None:
                    home[dependent] = within
                if row.get("received"):
                    received[dependent] = set(row["received"])
                parent[dependent] = (
                    target,
                    row["type"],
                    row["line"],
                    row["evidence"],
                    row["caught"],
                    row.get("handling"),
                    row.get("result_use"),
                )
                if row["type"] in DATA_HOPS or target in crossed:
                    crossed.add(dependent)
                if walking_behind:
                    behind[dependent] = behind.get(target, target)
                elif (
                    failure
                    and dependent not in crossed
                    and row["type"] == "CALLS"
                    and absorbs(row.get("handling"))
                ):
                    held.append(dependent)
                    continue
                if (
                    row["type"] == "REFERENCES_FUNCTION"
                    and target in invoked
                    and dependent not in seeds
                    and not row.get("returned")
                ):
                    # It passes the changed function on to code that calls
                    # it, which the walk follows: the change does not run
                    # through it, so its own callers (the startup code that
                    # registers every handler) are not reached from here.
                    # It is no entry point: it says where the value is
                    # passed. Code returning a value built from it
                    # (``return bind(f)``) hands the function to its
                    # callers, which the walk follows.
                    called.add(dependent)
                    stopped_passers.add(dependent)
                    continue
                if row["type"] == KEEPS:
                    # It uses what the wrapper keeps: it changes with it, its
                    # callers do not.
                    called.add(dependent)
                    continue
                if _through_value(row, nodes[target]):
                    through_value[dependent] = target
                    running.append(dependent)
                found.append(dependent)
            if capped or not seen:
                break
            # Then whether the targets nothing new calls are called by code
            # the walk reached before.
            waiting = [target for target in frontier if target not in called]
            batch = []
            for start in range(0, len(waiting), 2000):
                batch += await _rows(
                    tx,
                    _CALLED_BY_SEEN,
                    frontier=waiting[start : start + 2000],
                    repo_url=repo_url,
                    snapshot_id=snapshot_id,
                )
            batch = _called_by_seen(batch, set(seen))
            seen = []
        if capped:
            break
        # Code naming the function itself, or an interface method it
        # implements, picks the value it runs (``ref = skip ? skipLocked :
        # updateLocked``, ``write := storage.Write``): it calls it as by name.
        for node in await _naming(tx, running, through_value):
            del through_value[node]
        running = [node for node in running if node in through_value]
        # A passer the walk stopped at that also calls the code running the
        # function it passes (``Each(ids, patch)``) hands it on for its own
        # callers: the walk goes on from it.
        found += await _calling_passers(
            tx, running, through_value, passers, stopped_passers
        )
        running = []
        frontier = sorted(set(found))
    if reached_only:
        return set(depth), stopped
    frontier = cut_frontier
    if frontier and not capped:
        # Whether the last level still had dependents the limit left out.
        rows = await _rows(
            tx,
            "UNWIND $frontier AS id MATCH (t) WHERE elementId(t) = id "
            "MATCH (d)-[:" + "|".join(BACKWARD) + "]->(t) "
            "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
            "RETURN DISTINCT elementId(t) AS id",
            frontier=frontier,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        # They are called, so not entry points.
        called.update(row["id"] for row in rows)
        cut = len(rows)
    consumes = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
        "MATCH (n)-[:CONSUMES]->(c:Contract) "
        "RETURN elementId(n) AS id, collect(DISTINCT c.name) AS destinations",
        ids=[n for n in depth if not nodes[n].get("contract")],
    )
    consumers = {row["id"]: row["destinations"] for row in consumes}
    entries = []
    for node, info in nodes.items():
        if info.get("contract"):
            continue
        hop = parent.get(node)
        if hop is not None and hop[1] in _RECEIVED:
            # Downstream of the change: it receives the value.
            if node not in passed_on:
                label = (
                    nodes[hop[0]].get("name")
                    if hop[1] in (RECEIVES_VALUE, RECEIVES_RESPONSE)
                    else None
                )
                entries.append(("receives_value", label, node))
            continue
        kind, label = _entry(node, info, handles, consumers, called, hop)
        if kind is None:
            continue
        entries.append((kind, label, node))
    # Receivers that only log, count or trace the value, and test doubles
    # that receive it, are counted, not listed.
    quiet, doubles = await _observers(tx, nodes, parent, sinks, entries)
    left_out = _left_out(quiet, doubles, entries, nodes)
    dropped = _reached_through(quiet | doubles, parent)
    for node in dropped:
        for held_in in (nodes, depth, parent):
            held_in.pop(node, None)
    entries = [e for e in entries if e[2] not in dropped]
    owners = await _owners(
        tx,
        [
            node
            for kind, _, node in entries
            if kind in ("api", "consumer", "receives_value", "run", "uncalled")
        ],
        repo_url,
        snapshot_id,
    )
    entries = [
        (_owned_role(owners.get(node)) if kind == "uncalled" else kind, label, node)
        for kind, label, node in entries
    ]
    components = await _components(
        tx,
        sorted({info["file"] for info in nodes.values() if info.get("file")}),
        repo_url,
        snapshot_id,
    )
    completeness = await _completeness(
        tx, nodes, depth, seeds, repo_url, snapshot_id, capped, cut, max_depth
    )
    if view == "places":
        generated = await _generated(tx, sorted(components), repo_url, snapshot_id)
        code = await _code_lines(tx, nodes, depth, parent) if group is None else {}
        answer = _places(
            subject,
            root,
            seeds,
            nodes,
            depth,
            parent,
            entries,
            components,
            generated,
            completeness,
            behind,
            failure,
            group,
            crossed,
            passed_on,
            code,
            await _wrappers(tx, nodes, parent),
        )
        if left_out:
            answer["left_out"] = left_out
        if group is None and root.get("contract") and " reaches 0 places" in answer.get(
            "says", ""
        ):
            served = await _served_by_line(tx, seeds, root, subject)
            if served:
                answer["served_by"] = served
        if group is None:
            shared = await _shared_resources(tx, seeds, repo_url, snapshot_id)
            if shared:
                answer["shared_resources"] = [
                    f"{row['subject']}: {row['kind'].lower()} used in "
                    f"{row['users']:,} places; getBlastRadius("
                    f"subject={row['subject']!r}) lists them"
                    for row in shared
                ]
        if group is None and stops is None:
            same = await _same_data(
                tx, root.get("qualified_name") or subject, seeds, repo_url, snapshot_id
            )
            if same:
                answer["same_data"] = same
        if stops is not None:
            answer["guard"] = _guard_answer(stops, stopped, subject)
        return answer
    if view == "groups":
        return await _impact_groups(
            tx,
            subject,
            nodes,
            depth,
            parent,
            seeds,
            entries,
            components,
            completeness,
            repo_url,
            snapshot_id,
            max_groups,
            trace,
        )
    view = _View(nodes, depth, parent, owners, components)
    answer = view.answer(
        root, seeds, entries, completeness, max_entries, max_groups, group, offset
    )
    if group is None:
        # The entry points are where the change surfaces, not all it
        # reaches: the same block of every place goes with them.
        generated = await _generated(tx, sorted(components), repo_url, snapshot_id)
        answer["paste"] = _places(
            subject,
            root,
            seeds,
            nodes,
            depth,
            parent,
            entries,
            components,
            generated,
            completeness,
            behind,
            failure,
            None,
            crossed,
            passed_on,
            wrapped=await _wrappers(tx, nodes, parent),
        )["paste"]
    if left_out:
        answer["left_out"] = left_out
    if group is None:
        shared = await _shared_resources(tx, seeds, repo_url, snapshot_id)
        if shared:
            answer["shared_resources"] = [
                {
                    "kind": row["kind"],
                    "subject": row["subject"],
                    "users": row["users"],
                    "used_by_change_as": sorted(row["how"]),
                    **(
                        {"services": sorted(row["services"])} if row["services"] else {}
                    ),
                }
                for row in shared
            ]
    if group is None and stops is None:
        same = await _same_data(
            tx, root.get("qualified_name") or subject, seeds, repo_url, snapshot_id
        )
        if same:
            answer["same_data"] = same
    if stops is not None:
        answer["guard"] = _guard_answer(stops, stopped, subject)
    return answer


# What code uses that many places share: one call on it reaches them all.
_SHARED_USES = ("USES_DATASTORE", "PUBLISHES", "CONSUMES", "READS_CONFIG")
_SHARED_KINDS = ["Datastore", "MessageDestination", "ConfigKey"]


async def _shared_resources(tx, seeds, repo_url, snapshot_id):
    """The datastores, message destinations and configuration keys the
    changed code itself uses: each with how many places in the graph use it,
    the deployed services its address names, and the subject that walks from
    it (its name when no other contract or key has that name)."""
    uses = "|".join(_SHARED_USES)
    return await _rows(
        tx,
        "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
        "MATCH (s)-[r:" + uses + "]->(c) "
        "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
        "AND any(l IN labels(c) WHERE l IN $kinds) "
        "WITH c, collect(DISTINCT type(r)) AS how "
        "CALL { WITH c MATCH (u)-[:" + uses + "]->(c) "
        "RETURN count(DISTINCT u) AS users } "
        "CALL { WITH c OPTIONAL MATCH (c)-[:ADDRESSED_BY]->()-[:NAMES_SERVICE]->(v) "
        "RETURN [q IN collect(DISTINCT v.qualified_name) WHERE q IS NOT NULL] "
        "AS services } "
        "CALL { WITH c MATCH (o {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE (o:Contract OR o:ConfigKey OR o:EnvironmentVariable) "
        "AND o.name = c.name RETURN count(o) AS same } "
        "RETURN [l IN labels(c) WHERE l IN $kinds][0] AS kind, "
        "CASE WHEN same = 1 THEN c.name ELSE c.qualified_name END AS subject, "
        "users, how, services "
        "ORDER BY users DESC, kind, subject LIMIT 10",
        ids=list(seeds),
        kinds=_SHARED_KINDS,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )


async def _impact_groups(
    tx,
    subject,
    nodes,
    depth,
    parent,
    seeds,
    entries,
    components,
    completeness,
    repo_url,
    snapshot_id,
    max_groups,
    trace=None,
):
    """``view="groups"``: the reach folded into groups by its nearest shared
    point (``impact_groups.fold``), largest first, each with a label and a
    few examples. Every group is listed; ``max_groups`` only bounds how many
    carry examples. ``trace`` (a dict) gets ``members``: each reached
    place's group key, label and depth (``group_members``)."""
    points = impact_groups.interface_points(
        nodes, parent, depth, seeds, entries, components
    )
    owners = await _owners(tx, points, repo_url, snapshot_id) if points else {}
    groups = impact_groups.fold(
        nodes, parent, depth, seeds, entries, components, owners
    )
    listed = []
    for i, group in enumerate(groups):
        row = {
            "id": group["key"],
            "label": impact_groups.label(group, nodes),
            "places": len(group["members"]),
        }
        if i < max_groups:
            row["examples"] = [
                f"{nodes[n].get('file')}:{nodes[n].get('start_line') or '?'} "
                f"{nodes[n].get('name')}"
                for n in group["members"][:3]
            ]
        listed.append(row)
        if trace is not None:
            for n in group["members"]:
                trace.setdefault("members", {})[n] = {
                    "key": group["key"],
                    "label": row["label"],
                    "depth": depth.get(n),
                }
    return {
        "subject": subject,
        "places": sum(r["places"] for r in listed),
        "groups": listed,
        "completeness": completeness,
        "reading": (
            "Each group is the places reached through one shared point: a "
            "contract kind, an interface type, a shared step two or more of "
            "this change's callers go through, or the change itself; split "
            "by role, component, link kind and direct or further. All groups "
            "are listed; the first ones carry examples."
        ),
    }


async def _owners(tx, ids, repo_url, snapshot_id):
    """The class or interface holding each of these declarations: its name,
    file, whether it is an interface, its header and named base types."""
    rows = await _rows(
        tx,
        "UNWIND $ids AS id MATCH (m) WHERE elementId(m) = id "
        "MATCH (o:Symbol)-[:CONTAINS]->(m) "
        "WHERE o.repo_url = $repo_url AND o.snapshot_id = $snapshot_id "
        "AND (o:Class OR o:Interface OR o:Struct OR o:Trait OR o:Enum) "
        "OPTIONAL MATCH (o)-[:INHERITS_FROM|IMPLEMENTS]->(b) "
        "RETURN id, o.name AS name, o.file_path AS file, o:Interface AS interface, "
        "o.signature AS header, collect(DISTINCT b.name) AS bases",
        ids=ids,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    return {row["id"]: {k: v for k, v in row.items() if k != "id"} for row in rows}


def _owned_role(owner):
    """The role of an uncalled declaration from the type holding it."""
    if owner is None:
        return "uncalled"
    if owner["interface"]:
        return "interface"
    header = owner.get("header") or ""
    if owner["bases"] or _DECORATOR.search(header) or _HERITAGE.search(header):
        return "managed"
    return "uncalled"


async def _components(tx, files, repo_url, snapshot_id):
    """Each file's component: the innermost one a manifest declares, else
    its directory (two levels down). Read for the whole snapshot once
    (``snapshot_cached``): every step and walk asks about other files."""

    async def read():
        rows = await _rows(
            tx,
            "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id})"
            "-[:PART_OF]->(c:Component) "
            "WITH f.path AS path, c ORDER BY size(coalesce(c.root, '')) DESC, c.name "
            "RETURN path, collect(c.name)[0] AS component",
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        return {row["path"]: row["component"] for row in rows}

    declared = await snapshot_cached(tx, repo_url, snapshot_id, "file components", read)
    found = {}
    for path in files:
        if path in declared:
            found[path] = declared[path]
            continue
        parts = PurePosixPath(path).parts[:-1][:2]
        found[path] = "/".join(parts) + "/" if parts else "./"
    return found


def _entry(node, info, handles, consumers, called, parent=None):
    """The kind of entry point ``node`` is, and its label, or (None, None)."""
    if parent is not None and parent[1] == RUNS:
        # A job or callback the change runs: listed whoever calls it.
        return "run", None
    routes = [c for c in handles.get(node, ()) if c.get("contract_kind") in _API]
    if routes:
        return "api", ", ".join(sorted({c["name"] for c in routes}))
    if node in consumers:
        return "consumer", ", ".join(sorted(consumers[node]))
    path = info.get("file") or ""
    if _is_test(path):
        return ("test", None) if node not in called else (None, None)
    if node in called:
        return None, None
    if info.get("file_node"):
        return "module", None
    if (info.get("name") or "").split(".")[-1] == "main":
        return "main", None
    if path.endswith(_UI_SUFFIXES):
        return "ui", None
    return "uncalled", None


# The repository's own code the subject uses that other files use too: a
# shared piece. A change that misbehaves through one often needs its fix in
# the shared piece instead (a table cell every table row renders, a helper
# every caller passes through), which no walk up from the subject reaches.
_SHARED_PIECES_LIMIT = 10
_SHARED_PIECES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[:CALLS|REFERENCES|USES_TYPE|REFERENCES_FUNCTION]->(t:Symbol "
    "{repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE t.file_path IS NOT NULL AND t.file_path <> d.file_path "
    "WITH DISTINCT t, collect(DISTINCT d.file_path) AS own "
    "MATCH (o)-[:CALLS|REFERENCES|USES_TYPE|REFERENCES_FUNCTION]->(t) "
    "WHERE o.file_path IS NOT NULL AND o.file_path <> t.file_path "
    "AND NOT o.file_path IN own "
    "WITH t, count(DISTINCT o.file_path) AS users WHERE users > 0 "
    "RETURN t.name AS name, t.file_path AS file, t.start_line AS line, users "
    "ORDER BY users, file, line"
)


# Code elsewhere that uses what the change's declarations use: called,
# passed as a value, read, or named as a type. A piece more than
# ``_PEER_WIDEST`` declarations use is too common to mark a pattern.
_PEER_USES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[du:CALLS|REFERENCES_FUNCTION|READS_VALUE|USES_TYPE]->"
    "(t:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WITH t, collect(DISTINCT d.file_path) AS own, "
    "collect([type(du), du.result_use, du.decides, du.value_from]) AS mine "
    "MATCH (o)-[:CALLS|REFERENCES_FUNCTION|READS_VALUE|USES_TYPE]->(t) "
    "WITH t, own, mine, collect(DISTINCT o) AS users "
    "WHERE size(users) <= $widest "
    "UNWIND users AS o "
    "WITH t, own, mine, size(users) AS n, o "
    "WHERE o.file_path IS NOT NULL AND NOT o.file_path IN own "
    "AND o.file_path <> t.file_path "
    "MATCH (o)-[ou:CALLS|REFERENCES_FUNCTION|READS_VALUE|USES_TYPE]->(t) "
    "WITH o, t, n, mine, "
    "collect([type(ou), ou.result_use, ou.decides, ou.value_from]) AS theirs "
    "RETURN elementId(o) AS id, o.name AS name, o.file_path AS file, "
    "o.start_line AS line, t.qualified_name AS piece, t.name AS piece_name, n, "
    "mine, theirs, COUNT { MATCH (o)-[:CALLS|REFERENCES_FUNCTION|READS_VALUE|"
    "USES_TYPE]->(x:Symbol) RETURN DISTINCT x } AS uses"
)
# Code elsewhere that reads or writes the stored data (tables, collections,
# system catalogs) the change's declarations read or write: two queries over
# the same tables do the same work whoever runs them, a driver, a helper or
# another service. Each table is one piece, weighed by how few use it.
_PEER_DATA = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[du:READS|WRITES]->(t:DbTable "
    "{repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WITH t, collect(DISTINCT coalesce(d.file_path, d.path)) AS own, "
    "collect([type(du), null, null, null]) AS mine "
    "MATCH (o)-[:READS|WRITES]->(t) "
    "WITH t, own, mine, collect(DISTINCT o) AS users "
    "WHERE size(users) <= $widest "
    "UNWIND users AS o "
    "WITH t, own, mine, size(users) AS n, o, coalesce(o.file_path, o.path) AS file "
    "WHERE file IS NOT NULL AND NOT file IN own "
    "MATCH (o)-[ou:READS|WRITES]->(t) "
    "WITH o, t, n, mine, file, collect([type(ou), null, null, null]) AS theirs "
    "RETURN elementId(o) AS id, o.name AS name, file, "
    "o.start_line AS line, t.qualified_name AS piece, t.name AS piece_name, n, "
    "mine, theirs, COUNT { MATCH (o)-[:CALLS|REFERENCES_FUNCTION|READS_VALUE|"
    "USES_TYPE|READS|WRITES]->(x) RETURN DISTINCT x } AS uses"
)
# Code elsewhere holding a copy of the change's declarations' own code
# (SHARES_CODE, read from the text at index time): the declarations
# overlapping each shared run on the other side. A copy runs on its own, so
# no call, type or data link need join it to the change.
_PEER_COPIES = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "AND d.file_path IS NOT NULL AND d.start_line IS NOT NULL "
    "MATCH (:File {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "path: d.file_path})-[c:SHARES_CODE]->(g:File) "
    "UNWIND range(0, size(c.spans) - 2, 2) AS i "
    "WITH d, g, c, i WHERE c.spans[i] <= coalesce(d.end_line, d.start_line) "
    "AND c.spans[i + 1] >= d.start_line "
    "MATCH (o:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "file_path: g.path}) "
    "WHERE o.start_line <= c.partner_spans[i + 1] "
    "AND (coalesce(o.end_line, o.start_line) >= c.partner_spans[i] OR o:Value) "
    "RETURN elementId(o) AS id, o.name AS name, o.file_path AS file, "
    "o.start_line AS line, coalesce(o.end_line, o.start_line) AS end, "
    "o:Value AS value, "
    "d.file_path AS from_file, c.spans[i] AS from_start, "
    "c.spans[i + 1] AS from_end, c.partner_spans[i] AS start, "
    "c.partner_spans[i + 1] AS last, c.tokens AS tokens"
)
_PEER_COPIES_LIMIT = 3
_DATA = {"READS", "WRITES"}
_PEER_WIDEST = 50
_PEER_SHARED = 2
_PEER_RARE = 15
_RUNS = {"CALLS", "REFERENCES_FUNCTION"}
_RUNS_OR_TYPE = _RUNS | {"USES_TYPE"}
_PEER_HOW = {
    "READS_VALUE": "reads",
    "USES_TYPE": "takes or gives",
    "READS": "reads",
    "WRITES": "writes",
}
_PEER_LIMIT = 5
# Callers of a callee few code calls: those calling it do one job.
_SAME_CALLEE_FAN = 5
# Callers of a callee two calls away, when the callee between is called by
# few (``$fan``) and the far callee too: the change's declarations reach
# that one job through a helper of their own, as its other callers reach
# it directly.
_PEER_FAR_CALLEE = (
    "UNWIND $ids AS id MATCH (d) WHERE elementId(d) = id "
    "MATCH (d)-[:CALLS|REFERENCES_FUNCTION]->(m)-[:CALLS|REFERENCES_FUNCTION]->"
    "(t:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE m <> d AND t <> d AND t <> m "
    "AND COUNT { MATCH (x)-[:CALLS|REFERENCES_FUNCTION]->(m) RETURN DISTINCT x } "
    "<= $fan "
    "WITH t, collect(DISTINCT d.file_path) AS own, "
    "collect(DISTINCT elementId(m)) AS via "
    "MATCH (o)-[:CALLS|REFERENCES_FUNCTION]->(t) "
    "WITH t, own, via, collect(DISTINCT o) AS users WHERE size(users) <= $fan "
    "UNWIND users AS o "
    "WITH t, own, via, size(users) AS n, o "
    "WHERE NOT elementId(o) IN via AND NOT elementId(o) IN $ids "
    "AND o.file_path IS NOT NULL AND NOT o.file_path IN own "
    "AND o.file_path <> t.file_path "
    "RETURN DISTINCT elementId(o) AS id, o.name AS name, o.file_path AS file, "
    "o.start_line AS line, t.qualified_name AS piece, t.name AS piece_name, n, "
    "COUNT { MATCH (o)-[:CALLS|REFERENCES_FUNCTION|READS_VALUE|"
    "USES_TYPE]->(x:Symbol) RETURN DISTINCT x } AS uses"
)
# The declarations among ``ids`` calling any of ``adds``.
_CALLS_ANY = (
    "UNWIND $ids AS id MATCH (o)-[:CALLS|REFERENCES_FUNCTION]->(a) "
    "WHERE elementId(o) = id AND elementId(a) IN $adds RETURN DISTINCT id"
)
# Of ``adds``, those the declarations ``ids`` call already.
_CALLS_ANY_FROM = (
    "UNWIND $ids AS id MATCH (o)-[:CALLS|REFERENCES_FUNCTION]->(a) "
    "WHERE elementId(o) = id AND elementId(a) IN $adds "
    "RETURN DISTINCT elementId(a) AS id"
)


async def _same_pattern(tx, ids, repo_url, snapshot_id, adds=()):
    """Declarations in other files doing what the change's declarations
    do: they use at least ``_PEER_SHARED`` of the same pieces (functions,
    classes, values, types, stored data they read or write), pieces few
    declarations use weighing most. A
    place doing the same thing likely needs the same change, though no
    link from the change leads to it. Rows, best first.

    ``adds``: code the change makes its declarations call that they do not
    call yet (a new behaviour). Code calling one of the same few callees
    (``_SAME_CALLEE_FAN`` callers at most) on the same job without calling
    what the change adds may need the behaviour too, on one shared piece;
    so may code calling a few-caller callee the change's declarations reach
    through a helper of their own that few call."""
    peers = {}
    scope = {
        "ids": sorted(ids),
        "repo_url": repo_url,
        "snapshot_id": snapshot_id,
        "widest": _PEER_WIDEST,
    }
    for r in await _rows(tx, _PEER_USES, **scope) + await _rows(
        tx, _PEER_DATA, **scope
    ):
        if _is_test(r["file"] or ""):
            continue
        peer = peers.setdefault(
            r["id"],
            {
                "id": r["id"],
                "name": r["name"],
                "file": r["file"],
                "line": r["line"],
                "uses": r["uses"],
                "shared": {},
            },
        )
        mine = {link[0] for link in r["mine"]}
        theirs = {link[0] for link in r["theirs"]}
        peer["uses"] = max(peer["uses"] or 0, r["uses"] or 0)
        # Run on both sides: called on one, and called or named as a type
        # on the other (a class picked into a variable, then called through
        # it, is linked as a type use). Querying the same stored data is
        # work both do.
        run = bool(
            (_RUNS & mine and _RUNS_OR_TYPE & theirs)
            or (_RUNS_OR_TYPE & mine and _RUNS & theirs)
            or (_DATA & mine and _DATA & theirs)
        )
        # What both do with it, from the facts of each call: return its
        # answer, branch on it, hand it their own input.
        alike = _call_roles(r["mine"]) & _call_roles(r["theirs"])
        how = next(
            (role for role in _ROLES if role in alike),
            (
                "calls"
                if run and not mine <= _DATA
                else _PEER_HOW.get(min((mine & theirs) or theirs), "uses")
            ),
        )
        peer["shared"][r["piece"]] = (r["piece_name"], r["n"], run, how)
    lacking = set()
    if adds:
        for r in await _rows(tx, _PEER_FAR_CALLEE, **scope, fan=_SAME_CALLEE_FAN):
            if _is_test(r["file"] or "") or r["id"] in peers:
                continue
            peers[r["id"]] = {
                "id": r["id"],
                "name": r["name"],
                "file": r["file"],
                "line": r["line"],
                "uses": r["uses"],
                "shared": {r["piece"]: (r["piece_name"], r["n"], True, "calls")},
            }
        lacking = {
            i
            for i, p in peers.items()
            if len(p["shared"]) == 1
            and any(
                run and n <= _SAME_CALLEE_FAN for _, n, run, _ in p["shared"].values()
            )
        }
        if lacking:
            have = await _rows(tx, _CALLS_ANY, ids=sorted(lacking), adds=sorted(adds))
            lacking -= {r["id"] for r in have}
    rows = []
    for peer in peers.values():
        if len(peer["shared"]) < _PEER_SHARED and peer["id"] not in lacking:
            continue
        # Sharing only values and types (labels, constants, a request
        # type) marks code of the same kind, not code doing the same work:
        # at least one piece both run.
        if not any(run for _, _, run, _ in peer["shared"].values()):
            continue
        # Helpers many places call (date ranges, request parsing) mark code
        # of the same layer: at least one shared piece is rare.
        if not any(n <= _PEER_RARE for _, n, _, _ in peer["shared"].values()):
            continue
        weight = sum(1 / math.log2(1 + n) for _, n, *_ in peer["shared"].values())
        # Code that uses a great many pieces shares two with almost
        # anything: its weight falls with the square root of its breadth.
        weight /= math.sqrt(max(peer["uses"] or 1, 1))
        rows.append({**peer, "weight": round(weight, 3)})
    rows.sort(key=lambda p: (-p["weight"], p["file"], p["line"] or 0))
    copies = _copy_peers(await _rows(tx, _PEER_COPIES, **scope))
    copied = {c["id"] for c in copies}
    rows = [r for r in rows if r["id"] not in copied]
    return (copies + rows)[:_PEER_LIMIT]


def _copy_peers(found):
    """Peer rows from ``_PEER_COPIES`` rows: per shared run, the innermost
    declarations overlapping it on the other side (a method, not its
    class), largest copies first, ``_PEER_COPIES_LIMIT`` at most. A
    module-level value records only the line it is declared on: when no
    declaration overlaps the run, the value declared nearest before it
    holds it in its initializer."""
    runs = {}
    for r in found:
        if _is_test(r["file"] or ""):
            continue
        runs.setdefault((r["file"], r["start"], r["last"]), []).append(r)
    peers = {}
    for (file, start, last), held in runs.items():
        over = [r for r in held if r["end"] >= start]
        if not over:
            before = [r for r in held if r.get("value") and r["line"] <= start]
            over = sorted(before, key=lambda r: -r["line"])[:1]
        held = over
        for r in held:
            inner = any(
                o is not r
                and r["line"] <= o["line"]
                and o["end"] <= r["end"]
                and (o["line"], o["end"]) != (r["line"], r["end"])
                for o in held
            )
            if inner:
                continue
            peer = peers.setdefault(
                r["id"],
                {
                    "id": r["id"],
                    "name": r["name"],
                    "file": file,
                    "line": r["line"],
                    "uses": None,
                    "shared": {},
                    "copied": [],
                    "weight": 0,
                },
            )
            where = (
                f"{r['from_file']}:{r['from_start']}-{r['from_end']}",
                f"{start}-{last}",
            )
            if where not in peer["copied"]:
                peer["copied"].append(where)
            peer["weight"] = max(peer["weight"], r["tokens"] or 0)
    rows = sorted(
        peers.values(), key=lambda p: (-p["weight"], p["file"], p["line"] or 0)
    )
    return rows[:_PEER_COPIES_LIMIT]


# What a call's facts say the caller does with it, strongest first:
# its answer is what the caller returns, decides a branch, or the call
# takes the caller's own input.
_ROLES = ("returns", "branches on", "passes its input to")


def _call_roles(links):
    roles = set()
    for kind, use, decides, value_from in links:
        if kind not in _RUNS:
            continue
        if use == "returned":
            roles.add("returns")
        if (decides or "").startswith("answer"):
            roles.add("branches on")
        if any(
            t.startswith("p") and t[1:].isdigit()
            for source in value_from or ()
            for t in source.split(":", 1)[-1].split(",")
        ):
            roles.add("passes its input to")
    return roles


_SAME_WORK_WORDS = {
    "returns": "returns the result of {}",
    "branches on": "branches on {}",
    "passes its input to": "passes its own input to {}",
    "calls": "calls {}",
    "reads": "reads {}",
    "writes": "writes {}",
    "takes or gives": "takes or gives {}",
}


def same_work(peer, most=3):
    """What a peer shares with the change, by what both do with each
    piece, the least used pieces first: ``returns the result of A; branches
    on B; calls C; reads D``. Each phrase is a fact both sides' links hold
    (``_call_roles``), never read from names. A copy says which lines
    repeat which: ``repeats the code of a.ts:93-101 (here lines 39-49)``."""
    if peer.get("copied"):
        return "; ".join(
            f"repeats the code of {there} (here lines {here})"
            for there, here in peer["copied"][:most]
        )
    by = {}
    for name, n, _, how in sorted(
        peer["shared"].values(), key=lambda s: (s[1], s[0] or "")
    ):
        names = by.setdefault(how, [])
        if name not in names:
            names.append(name)
    return "; ".join(
        words.format(", ".join(names[:most]))
        for how, words in _SAME_WORK_WORDS.items()
        if (names := by.get(how))
    )


def _same_pattern_lines(rows):
    return [
        f"{p['file']}:{p['line']} {p['name']} does the same work: {same_work(p)}"
        for p in rows
    ]


async def _shared_pieces(tx, ids, repo_url, snapshot_id):
    """``file:line`` lines naming the shared pieces the declarations
    ``ids`` use (see ``_SHARED_PIECES``), the least widely used first: a
    piece few files share is more likely where a fix for this change goes
    than one the whole codebase leans on."""
    rows = [
        r
        for r in await _rows(
            tx,
            _SHARED_PIECES,
            ids=sorted(ids),
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        if not _is_test(r["file"] or "")
    ]
    shown = [
        f"{r['file']}:{r['line']} {r['name']} (used from {r['users']} other "
        f"file{'s' if r['users'] != 1 else ''})"
        for r in rows[:_SHARED_PIECES_LIMIT]
    ]
    if len(rows) > _SHARED_PIECES_LIMIT:
        shown.append(
            f"and {len(rows) - _SHARED_PIECES_LIMIT} more used more widely: read "
            "them with queryGraph"
        )
    return shown, rows[:_SHARED_PIECES_LIMIT]


# Files the walk reached, weighed by how often history changed them in the
# same commits as the files the change starts in (CHANGED_WITH, written at
# index time). History only orders reached files; it adds none.
_CHANGED_WITH_REACHED = (
    "MATCH (s:File {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE s.path IN $starts "
    "MATCH (s)-[c:CHANGED_WITH]->(f:File) WHERE f.path IN $reached "
    "RETURN f.path AS file, sum(c.weight) AS weight, max(c.commits) AS commits, "
    "collect(DISTINCT s.path) AS with ORDER BY weight DESC, file"
)
_LIKELY_LIMIT = 10


def reached_files(nodes, depth, seeds):
    """(files the change starts in, {reached file: (first line, name)}) of
    a walk: code it reached beyond its start, tests and contracts aside."""
    starts = {nodes[n].get("file") for n in seeds if nodes.get(n, {}).get("file")}
    first = {}
    for n, d in depth.items():
        info = nodes[n]
        file = info.get("file")
        if d <= 0 or not file or _is_test(file) or info.get("contract"):
            continue
        if info.get("file_node"):
            continue
        line = info.get("start_line") or 0
        if file not in first or line < first[file][0]:
            first[file] = (line, _place_name(info))
    return starts, first


async def likely_fix_places(tx, starts, reached, listed, shared, repo_url, snapshot_id):
    """At most ``_LIKELY_LIMIT`` places a fix for a change most likely
    goes, one per file, in three tiers: lists that hold the change's
    siblings but not it (``suspects.belongs_in``); shared code it uses,
    least widely used first (``_shared_pieces`` rows); then the ``reached``
    files ({file: (line, name)}), those history most often changed together
    with the ``starts`` files first. Places with none of these signals are
    left to the full answer."""
    out, seen = [], set(starts)

    def add(file, line):
        if file and file not in seen and not _is_test(file):
            seen.add(file)
            out.append(line)

    for r in listed:
        add(
            r["file"],
            f"{r['file']}:{r['line']} lists {', '.join(r['siblings'][:3])} but not "
            f"{r['subject']}",
        )
    for r in shared:
        add(
            r["file"],
            f"{r['file']}:{r['line']} {r['name']}: shared code this uses, from "
            f"{r['users']} other file{'s' if r['users'] != 1 else ''}",
        )
    files = sorted(set(reached) - seen)
    if starts and files and len(out) < _LIKELY_LIMIT:
        for r in await _rows(
            tx,
            _CHANGED_WITH_REACHED,
            starts=sorted(starts),
            reached=files,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        ):
            line, name = reached[r["file"]]
            add(
                r["file"],
                f"{r['file']}:{line} {name}: reached, and changed in the same "
                f"commits as {', '.join(sorted(r['with'])[:2])} "
                f"({r['commits']} commit{'s' if r['commits'] != 1 else ''})",
            )
            if len(out) >= _LIKELY_LIMIT:
                break
    return out[:_LIKELY_LIMIT]


async def _completeness(
    tx, nodes, depth, seeds, repo_url, snapshot_id, capped, cut, max_depth
):
    """What the walk could not see."""
    targets = [
        n
        for n in depth
        if not nodes[n].get("contract") and not nodes[n].get("file_node")
    ]
    names = sorted(
        {
            (nodes[n].get("name") or "").split(".")[-1]
            for n in targets
            if (nodes[n].get("name") or "")
        }
    )
    qualified = sorted({nodes[n]["qualified_name"] for n in targets})
    # The unresolved calls whose candidates name these declarations
    # (ambiguous: only an ambiguous call has candidates), and those named
    # like one with no candidates. Both are index seeks: a call's name is
    # the last name of its callee (``c.req.param`` calls ``param``).
    ambiguous = await _rows(
        tx,
        "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "status: 'ambiguous'}) "
        "WHERE any(c IN coalesce(u.candidates, []) WHERE c IN $qualified) "
        "RETURN count(u) AS n",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        qualified=qualified,
    )
    ambiguous = [row for row in ambiguous if row["n"]]
    named = await _rows(
        tx,
        "UNWIND $names AS name "
        "MATCH (u:UnresolvedCall {repo_url: $repo_url, snapshot_id: $snapshot_id, "
        "name: name}) "
        # A call the resolver placed outside the repository is decided: it
        # runs a library, not one of these.
        "WHERE u.candidates IS NULL AND NOT coalesce(u.reason, '') IN $external "
        "RETURN name, count(u) AS n ORDER BY n DESC, name",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
        names=names,
        external=sorted(EXTERNAL_REASONS),
    )
    coverage = await _rows(
        tx,
        "MATCH (c:EdgeCoverage {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
        "WHERE c.family = 'CALLS' AND NOT c.status IN ['linked', 'no_sites'] "
        "RETURN c.language AS language, c.status AS status ORDER BY language",
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    unresolved = sum(row["n"] for row in named)
    suspect, more = await suspects.look_here(
        tx, list(depth), repo_url, snapshot_id, rows=_rows
    )
    listed, listed_more = await suspects.belongs_in(
        tx, list(depth), repo_url, snapshot_id, rows=_rows
    )
    shared, shared_rows = await _shared_pieces(tx, seeds, repo_url, snapshot_id)
    peers = await _same_pattern(tx, seeds, repo_url, snapshot_id)
    starts, reached = reached_files(nodes, depth, seeds)
    likely = await likely_fix_places(
        tx, starts, reached, listed, shared_rows, repo_url, snapshot_id
    )
    return {
        **({"likely_fix_places": likely} if likely else {}),
        **({"look_here": suspects.lines(suspect, more)} if suspect else {}),
        **(
            {"belongs_in": suspects.belongs_in_lines(listed, listed_more)}
            if listed
            else {}
        ),
        **({"shared_uses": shared} if shared else {}),
        **({"same_pattern": _same_pattern_lines(peers)} if peers else {}),
        "walk": (
            f"cut: more than {len(depth)} declarations"
            if capped
            else (
                f"cut at depth {max_depth}: {cut} declarations there have callers"
                if cut
                else "complete over the stored links"
            )
        ),
        "ambiguous_calls_naming_these": ambiguous[0]["n"] if ambiguous else 0,
        "unresolved_calls_with_these_names": unresolved,
        "unresolved_by_name": {row["name"]: row["n"] for row in named[:8]},
        **(
            {
                "calls_not_compiler_linked": {
                    r["language"]: r["status"] for r in coverage
                }
            }
            if coverage
            else {}
        ),
    }


def _chain(node, nodes, parent, shown):
    """``entry > ... > changed``, by name, crossing contracts in brackets.
    A chain that joins one listed before stops there, at ``name ...``: the
    rest is as that chain has it."""
    text = _hop_name(nodes[node])
    while node in parent:
        hop = parent[node]
        text += (
            " (receives value from) "
            if hop[1] in VALUE_HOPS + (STORES_VALUE,)
            else (
                " (possibly the same table as) "
                if hop[1] == "POSSIBLY_SHARED"
                else " > "
            )
        )
        node = hop[0]
        if node in shown and node in parent:
            text += _hop_name(nodes[node]) + " ..."
            break
        shown.add(node)
        text += _hop_name(nodes[node])
    return text


def _header(owner):
    """A class header on one line, cut short."""
    text = " ".join((owner.get("header") or "").split())
    return text if len(text) <= 100 else text[:97] + "..."


# A failure of these subjects is the usual question: walked as a failure by
# default. A message destination's failure is stale data, walked as a
# change.
_FAILS = ("Datastore", "Component")
# Hops over data: what lies past one sees stale or missing data when the
# change fails, not its error.
DATA_HOPS = (
    "READS",
    "READS_COLUMN",
    "READS_FIELD",
    "READS_VALUE",
    "READS_METADATA",
    "CONSUMES",
    DELIVERS,
    *VALUE_HOPS,
    # A field a reader of the changed value stores it in.
    "STORES_VALUE",
    # A field holding the same datum.
    COPIED_FROM,
    COPIED_TO,
)
# Hops after which a place acts on the change itself: it reads the value
# or the data it went into, writes or stores it, sends it in a request or
# answers with it. A place reached only by a call, or handed the value as
# an argument, passes it on until one of these.
_ACTING_HOPS = (
    *VALUE_READS,
    "READS_METADATA",
    "CONSUMES",
    DELIVERS,
    # A field that holds the value is not code that acts: its readers are.
    *(hop for hop in VALUE_CHANGES if hop != STORES_VALUE),
    "WRITES_FIELD",
    "WRITES_VALUE",
    SENDS_VALUE,
    RESPONDS_VALUE,
    RECEIVES_VALUE,
)
# Entry points that are only the end of the graph.
_WEAK_ENTRIES = ("module", "uncalled", "interface")
_STALE = "works on stale or missing data"
# Answers longer than this many place lines list fewer per group.
_LINES = 60
_PASS_EXAMPLES = 3
# What a catch does that hands the failure on to the caller after all.
_PASSES_FAILURE = ("rethrows", "returns the error", "panics", "passes to")


def _fails_by_default(root):
    return root.get("contract_kind") in _FAILS


def absorbs(handling):
    """Whether a caught call's handler (``catch_handling``) carries on
    without the failure: a fallback, a log, an empty result. Unknown
    handling does not stop the walk."""
    return bool(handling) and not handling.startswith(_PASSES_FAILURE)


async def _generated(tx, files, repo_url, snapshot_id):
    """The files a generator wrote (``generated_by`` on the File node)."""
    rows = await _rows(
        tx,
        "UNWIND $files AS path "
        "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path}) "
        "WHERE f.generated_by IS NOT NULL RETURN collect(path) AS paths",
        files=files,
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    return set(rows[0]["paths"]) if rows else set()


# Hops through which a place only passes the change on to its own callers.
_PASS_ON = (
    "CALLS",
    "DISPATCHES_TO",
    "REFERENCES_FUNCTION",
    "USES_FIXTURE",
    "USES_DEPENDENCY",
    DELIVERS,
)
# The walk's own hops, in words (the rest are the shared format's).
_HOP_WORDS = {
    PASSES_VALUE: ("gets the changed value from {t}", 35),
    FILLS_VALUE: ("gets the changed value in what it hands {t}", 35),
    STORES_VALUE: ("holds the changed value {t} stores in it", 40),
    COPIED_FROM: ("is copied into {t}", 40),
    COPIED_TO: ("holds a copy of {t}", 40),
    SENDS_VALUE: ("sends the changed value to {t}", 23),
    RECEIVES_VALUE: ("receives the changed value from {t}", 24),
    RESPONDS_VALUE: ("answers {t} with the changed value", 23),
    RECEIVES_RESPONSE: ("gets the changed value back from {t}", 24),
    PUBLISHES_ON: ("publishes on a channel of {t}", 12),
    "ON_DATASTORE": ("uses a channel on {t}", 13),
    DELIVERS: ("gets what {t} receives", 43),
    RUNS: ("runs inside {t}", 41),
    KEEPS: ("uses what {t} keeps of the method it wraps", 42),
}
# What a failure does at an entry point that does not handle it.
_ENTRY_FAILS = {
    "api": "{label} fails",
    "consumer": "handling {label} fails",
    "run": "the job fails",
    "main": "the program fails",
    "ui": "the page shows an error",
    "module": "loading the file fails",
}
# What an entry point is, when the subject changes.
_ENTRY_IS = {
    "api": "serves {label}",
    "consumer": "consumes {label}",
    "run": "runs inside the change",
    "main": "program entry point",
    "ui": "page or component",
    "module": "runs when the file loads",
    "interface": "interface method nothing in the graph calls",
    "managed": "run by a framework",
    "uncalled": "nothing in the graph calls it",
}
_BEHIND_LISTED = 15


_HANDLERS_OF = (
    "UNWIND $ids AS i MATCH (c) WHERE elementId(c) = i "
    "MATCH (h)-[:HANDLES|CONSUMES]->(c) "
    "RETURN DISTINCT coalesce(h.qualified_name, h.name, h.path) AS name, "
    "coalesce(h.file_path, h.path) AS file, h.start_line AS line"
)


async def _served_by_line(tx, seeds, root, subject):
    """For an entry point nothing in the repository calls: the code that
    serves it, and how to ask what that code reaches."""
    rows = await _rows(tx, _HANDLERS_OF, ids=sorted(seeds))
    if not rows:
        return None
    named = [
        f"{fmt.short_name(r['name']) or r['name']} ({r['file']}"
        + (f":{r['line']}" if r["line"] else "")
        + ")"
        for r in rows[:3]
    ]
    first = fmt.short_name(rows[0]["name"]) or rows[0]["name"]
    return (
        f"{_subject_words(root)} is served by {', '.join(named)}. Nothing in "
        "the repository calls it, so whoever calls it is outside. What the "
        f"code serving it reaches: getBlastRadius(subject={first!r})"
    )


def _subject_words(root):
    if root.get("contract"):
        kind = (root.get("contract_kind") or "contract").lower()
        if kind == "component":
            kind = "service"
        return f"{kind} {root.get('name')}"
    if root.get("file_node"):
        return root.get("file") or "?"
    return root.get("name") or fmt.short_name(root.get("qualified_name"))


def _place_name(info):
    if info.get("file_node"):
        return info.get("file") or "?"
    return info.get("name") or fmt.short_name(info.get("qualified_name"))


def _hop_target(info):
    if info.get("contract"):
        return info.get("name") or fmt.short_name(info.get("qualified_name"))
    return _place_name(info)


_DATA_WORDS = {
    "DbTable": "table",
    "DbColumn": "column",
    "MessageDestination": "messages on",
    "ConfigKey": "setting",
    "EnvironmentVariable": "variable",
    "MetadataKey": "metadata",
}


def _data_words(node):
    """``table d_b_instance``, ``messages on chan:x``, ``Name's value``."""
    kind = _DATA_WORDS.get(node.get("contract_kind"))
    if kind:
        return f"{kind} {node.get('name')}"
    if node.get("contract"):
        return node.get("name")
    return f"the value from {_place_name(node)}"


def _stale_from(outcome, data):
    """Name the data a stale outcome comes from."""
    if outcome == _STALE and data:
        return f"works on stale or missing data from {data}"
    return outcome


def _outcome(failure, hop, entry, stale=False):
    """What happens at a place: what its catch does with the failure, or
    what a failure or change does at an entry point."""
    caught, handling = (hop[4], hop[5]) if len(hop) > 5 else (None, None)
    kind, label = entry if entry else (None, None)
    if failure and stale:
        return _STALE
    if failure:
        if handling:
            if handling == "returns the error":
                return "returns the error to its callers"
            return handling
        if caught:
            return "catches the error"
        if kind in _ENTRY_FAILS:
            return _ENTRY_FAILS[kind].format(label=label or "the request")
        if kind == "test":
            return "the test fails"
        if kind:
            return "the error reaches whatever calls it from outside the graph"
        return "the error passes to its callers"
    if kind in _ENTRY_IS:
        return "entry point: " + _ENTRY_IS[kind].format(label=label or "a route")
    return None


def _places(
    subject,
    root,
    seeds,
    nodes,
    depth,
    parent,
    entries,
    components,
    generated,
    completeness,
    behind,
    failure,
    group,
    crossed=frozenset(),
    passed_on=frozenset(),
    code=None,
    wrapped=None,
):
    """The answer in the shared format (``answer_format``): one line per
    place, by component, what happens there; what only passes the change on
    counted; what sits behind a handled failure counted per handler.
    ``code``: {node: the source text of the line the change reaches it
    on}, said on the place's paste line. ``wrapped``: see ``_wrappers``."""
    wrapped = wrapped or {}
    entry_of = {node: (kind, label) for kind, label, node in entries}
    exercising = []

    def exercises(node):
        """Whether a test reaches the subject itself: it calls or passes
        the subject, or requests a contract the subject serves."""
        hop = parent.get(node)
        if hop is None:
            return False
        if depth.get(hop[0]) == 0:
            return True
        if (nodes.get(hop[0]) or {}).get("contract"):
            up = parent.get(hop[0])
            return up is not None and depth.get(up[0]) == 0
        return False

    def direct(node):
        return depth.get(node) == 0 or bool(nodes[node].get("contract"))

    def nearest(node):
        """The code nearest the subject on ``node``'s chain."""
        found, seen = None, set()
        while node in parent and node not in seen:
            seen.add(node)
            if direct(parent[node][0]):
                return node
            node = parent[node][0]
        return found

    def component_of(node):
        return components.get(nodes[node].get("file"), "./")

    local = {}

    def inside(node):
        """Code hops from where the change entered ``node``'s component:
        0 where it crosses in (a data or contract hop, a call from another
        component, or the subject itself), more for plumbing behind that."""
        chain, seen = [], set()
        while node not in local and node not in seen:
            seen.add(node)
            hop = parent.get(node)
            if (
                hop is None
                or direct(hop[0])
                or hop[1] in DATA_HOPS
                or component_of(hop[0]) != component_of(node)
            ):
                local[node] = 0
                break
            chain.append(node)
            node = hop[0]
        base = local.get(node, 0)
        for offset, member in enumerate(reversed(chain), start=1):
            local[member] = base + offset
        return local[chain[0]] if chain else local[node]

    sources = {}

    def source(node):
        """The data a place reached across: the table, column, channel or
        value its chain last read, in words; None when it read none."""
        chain, seen, found = [], set(), None
        while node in parent and node not in seen and node not in sources:
            seen.add(node)
            chain.append(node)
            hop = parent[node]
            if hop[1] in DATA_HOPS:
                found = _data_words(nodes[hop[0]])
                break
            node = hop[0]
        else:
            found = sources.get(node)
        for member in chain:
            sources[member] = found
        return found

    def call(name):
        return f"getBlastRadius(subject={subject!r}, group={name!r})"

    def ask(name):
        # The subject is said once, in ``list_a_group``.
        return f"group={name!r}"

    places, tests, noise, held = [], [], [], defaultdict(list)
    for node, info in nodes.items():
        if not depth.get(node) or info.get("contract"):
            continue
        if node in behind:
            held[behind[node]].append(node)
            continue
        hop = parent[node]
        target = nodes[hop[0]]
        entry = entry_of.get(node)
        stale = node in crossed
        # A catch matters to a failure that reaches it as an error.
        # A caught call decides what happens next: a place either way, and
        # in a failure, where the error stops.
        guarded = bool(not (failure and stale) and len(hop) > 4 and hop[4])
        caught = failure and guarded
        if hop[1] in _HOP_WORDS:
            words, rank = _HOP_WORDS[hop[1]]
            words = words.format(t=_hop_target(target))
        else:
            words, rank = fmt.mechanism([hop[1]], [target.get("qualified_name")])
            if target.get("contract"):
                words = words.replace(
                    fmt.short_name(target.get("qualified_name")) or "it",
                    _hop_target(target),
                    1,
                )
        if node in wrapped:
            # A wrapper implementing the method it calls: it changes with
            # what it wraps (a cache to invalidate, a check to keep).
            words = (
                f"wraps {_hop_target(target)}: implements "
                f"{'it' if wrapped[node] else 'the same method'} and calls it"
            )
        first = nearest(node)
        if first is not None and first not in (node, hop[0]):
            words += f" (through {_place_name(nodes[first])})"
        # Each group shows first where the change crosses into its
        # component and the entry points that serve users there; the
        # plumbing between them is counted under "more". A caught call is
        # first: it decides what happens next.
        hops = inside(node)
        if caught:
            tier = 0
        elif guarded or hops == 0 or node in wrapped:
            tier = 1
        elif entry is not None and entry[0] in _STRONG_ENTRIES:
            tier = 2
        elif entry is None:
            tier = 3
        else:
            # An uncalled method or a module: the end of the graph, not a
            # place where behaviour changes.
            tier = 4
        rank = tier * 1000 + min(hops, 99) * 10 + min(rank, 99) // 10
        # Where users or operators see the change: an entry point, or a
        # catch that decides what they get.
        visible = caught or (entry is not None and entry[0] in _STRONG_ENTRIES)
        file = info.get("file")
        place = fmt.Place(
            file=file,
            # A line in the code that hands the place the value is not
            # the place's own: the place is where it is declared.
            line=(
                None
                if info.get("file_node")
                else (
                    info.get("start_line")
                    if (code or {}).get(node, (None, None))[1]
                    else hop[2] or info.get("start_line")
                )
            ),
            name=_place_name(info),
            mechanism=words,
            rank=rank,
            outcome=_stale_from(
                _outcome(failure, hop, entry, stale),
                # A direct reader's mechanism names the data already.
                None if hop[1] in DATA_HOPS else source(node),
            ),
            component=components.get(file, "./"),
            generated=file in generated,
            # In a change, a caller of changed code only passes it on; in a
            # failure, every caller sees the error or the stale data.
            passes_on=(
                not failure
                and node not in wrapped
                and hop[1] in _PASS_ON
                and not direct(hop[0])
                and not guarded
                and entry is None
            ),
            extra={
                "handled": caught and absorbs(hop[5] if len(hop) > 5 else None),
                "visible": visible,
                "hops": hops,
                "depth": depth.get(node, 99),
                "code": (code or {}).get(node),
                # In a change, whether the place acts on it or only passes
                # it on; in a failure every caller sees the error.
                # (Every value hop counts as crossing data, so ``stale``
                # says nothing here: the hop itself does.)
                # An entry point acts only by its own hop: a command that
                # calls a client which returns the value passes it on.
                # A request to a contract further along whose response
                # carries the value gets the whole response: it acts only
                # where it reads the field (READS_FIELD), not by calling.
                "acts": failure
                or depth.get(hop[0]) == 0
                or hop[1] in _ACTING_HOPS
                or node in wrapped,
                # A module that loads or a method nothing calls, wherever
                # the change enters it: a Go call checked with
                # ``if err != nil`` is guarded, but only a caught failure
                # decides what happens there. Code a framework runs is not
                # weak: it is how a service serves.
                "weak": entry is not None and entry[0] in _WEAK_ENTRIES and not caught,
            },
        )
        if (entry and entry[0] == "test") or _is_test(file):
            tests.append(place)
            if exercises(node):
                exercising.append(place)
        elif not direct(hop[0]) and _is_noise(info):
            noise.append(place)
        else:
            places.append(place)
    subject_words = _subject_words(root)
    if group == "tests":
        # Tests that call it, request its route or pass it on themselves
        # come first: they exercise it. The rest reach it through other
        # code (a shared helper, data both touch) and are counted after.
        direct = [p for p in tests if any(p is q for q in exercising)]
        further = [p for p in tests if not any(p is q for q in exercising)]
        says = f"{fmt.counted(tests, unit='test')} reach {subject_words}"
        if further and direct:
            says += (
                f": {len(direct)} call it, pass it or request its route "
                f"themselves; {len(further)} more only through other code, "
                "listed after"
            )
        return {
            "says": says + ".",
            "tests": _cap_lines(
                [p.line_text() for p in sorted(direct, key=_order)]
                + [p.line_text() for p in sorted(further, key=_order)]
            ),
        }
    if group == "unlinked":
        found = completeness.get("look_here") or []
        return {
            "says": f"{len(found)} line(s) name {subject_words} with no link "
            "the graph holds.",
            "unlinked": found,
        }
    if group == "mocks":
        return {
            "says": f"{fmt.counted(noise)} in mocks and fakes reach {subject_words}.",
            "mocks": _cap_lines([p.line_text() for p in sorted(noise, key=_order)]),
        }
    shown = _fit(places, ask, group)
    if group is not None and not shown["by_component"]:
        names = sorted(fmt.groups(places, fmt.PER_GROUP))
        raise ValueError(
            f"no group {group}; pass a component from by_component"
            + (f" ({', '.join(names[:8])})" if names else "")
            + ", tests or logging"
        )
    changing = [p for p in places if not p.passes_on]
    passing = len(places) - len(changing)
    behind_total = sum(len(v) for v in held.values())
    if failure:
        says = f"If {subject_words} fails, {fmt.counted(changing)} are affected"
        handled = sum(1 for p in changing if p.extra.get("handled"))
        stale = sum(1 for p in changing if (p.outcome or "").startswith(_STALE))
        fails = sum(
            1
            for p in changing
            if p.outcome and p.outcome.endswith(("fails", "shows an error"))
        )
        parts = []
        if handled:
            parts.append(f"{handled:,} handle the error and carry on")
        if fails:
            parts.append(f"{fails:,} entry points fail")
        if stale:
            parts.append(f"{stale:,} work on stale or missing data")
        if passing:
            parts.append(f"{passing:,} more only pass the error on")
        if behind_total:
            parts.append(
                f"{behind_total:,} behind a handled error get a fallback instead"
            )
    else:
        says = f"Changing {subject_words} reaches {fmt.counted(changing)}"
        parts = [f"{passing:,} more only pass it on"] if passing else []
    if tests:
        parts.append(f"{fmt.counted(tests, unit='test')}: {ask('tests')}")
    if noise:
        parts.append(f"{fmt.counted(noise)} in mocks and fakes: {ask('mocks')}")
    answer = {"says": says + (": " + "; ".join(parts) if parts else "") + "."}
    answer.update(shown)
    if group is not None:
        for entry in answer["by_component"]:
            entry["places"] = _cap_lines(entry["places"])
        return answer
    if held:
        lines = []
        for catcher, members in sorted(
            held.items(), key=lambda kv: (-len(kv[1]), _place_name(nodes[kv[0]]))
        ):
            hop = parent[catcher]
            info = nodes[catcher]
            where = info.get("file") or "?"
            if hop[2] or info.get("start_line"):
                where += f":{hop[2] or info.get('start_line')}"
            lines.append(
                f"{fmt.counted([_fake(nodes[m], components) for m in members])} "
                f"behind {_place_name(info)} ({where}): they get its fallback "
                f"({hop[5] if len(hop) > 5 and hop[5] else 'caught'}), not the error"
            )
        answer["behind_handled_errors"] = lines[:_BEHIND_LISTED]
        if len(lines) > _BEHIND_LISTED:
            answer["behind_handled_errors"].append(
                f"{len(lines) - _BEHIND_LISTED} more handlers"
            )
    contracts = sorted(
        {
            f"{(nodes[n].get('contract_kind') or 'contract').lower()} "
            f"{nodes[n].get('name')}"
            for n in depth
            if depth[n] > 0 and nodes[n].get("contract")
        }
    )
    if contracts:
        answer["crosses"] = ", ".join(contracts[:20]) + (
            f" and {len(contracts) - 20} more" if len(contracts) > 20 else ""
        )
    blind = []
    if not completeness["walk"].startswith("complete"):
        blind.append(f"the walk was {completeness['walk']}")
    for language, status in completeness.get("calls_not_compiler_linked", {}).items():
        blind.append(
            f"{language} calls were not all linked by a compiler "
            f"({status.replace('_', ' ')})"
        )
    if completeness.get("look_here"):
        answer["look_here"] = completeness["look_here"]
        blind.append(
            "places name what this reaches the way a link would, but the graph "
            "holds no link from them: read each line in look_here"
        )
    if completeness.get("likely_fix_places"):
        answer["likely_fix_places"] = completeness["likely_fix_places"]
    if completeness.get("shared_uses"):
        answer["shared_uses"] = completeness["shared_uses"]
    if completeness.get("same_pattern"):
        answer["same_pattern"] = completeness["same_pattern"]
        blind.append(
            "code elsewhere does the same work (calls the same uncommon code), "
            "though no link leads there: read each line in same_pattern and "
            "decide whether the same change belongs there"
        )
    if completeness.get("belongs_in"):
        answer["belongs_in"] = completeness["belongs_in"]
        blind.append(
            "lists name routes, settings or packages like these but not them: decide "
            "for each line in belongs_in whether they belong there"
        )
    answer["completeness"] = fmt.completeness(
        unlinked=completeness["unresolved_by_name"],
        ambiguous=completeness["ambiguous_calls_naming_these"],
        blind=blind,
    )
    with_more = [
        g["component"]
        for g in shown["by_component"]
        if g.get("more") or g.get("only_pass_it_on")
    ]
    if with_more:
        answer["next"] = (
            "paste names every place: report from it. To see what happens at "
            "each place of one component, list it: "
            f"{call(with_more[0])}"
        )
    elif held:
        top = max(held, key=lambda k: len(held[k]))
        answer["next"] = (
            "To see who relies on a fallback, ask about its handler: "
            f"getBlastRadius(subject={nodes[top].get('qualified_name')!r})"
        )
    else:
        answer["next"] = "Each line says where to look and what happens there."
    answer["list_a_group"] = call("<component, tests or logging>")
    hand = [p for p in changing if not p.generated]
    # Every place, one line per file: the groups above show what happens at
    # the first places of each component; this lists them all.
    # The complete list leads: an agent reads the top of an answer first.
    # The whole answer keeps near ``_ANSWER_CHARS``. The paste block comes
    # first: it gets what the rest leaves besides the component groups, at
    # least ``_PASTE_MIN``; the groups then get what is left, the largest
    # first, the rest named with their call.
    groups = answer.get("by_component", [])
    rest = len(json.dumps({k: v for k, v in answer.items() if k != "by_component"}))
    paste = fmt.paste_by_file(
        hand,
        limit=max(_PASTE_MIN, _ANSWER_CHARS - rest - _GROUPS_MIN),
        rest="list them by group: " + call("<component>"),
        **_consequence(hand),
    )
    room = _ANSWER_CHARS - rest - len(json.dumps(paste))
    while groups and len(json.dumps(groups)) > max(room, _GROUPS_MIN):
        described = [g for g in groups if g.get("places")]
        if not described:
            break
        last = described[-1]
        last["more"] = f"{len(last['places'])} listed by {call(last['component'])}"
        last["places"] = []
    answer = {
        "says": answer["says"],
        "paste": paste,
        **{k: v for k, v in answer.items() if k != "says"},
    }
    answer["rings"] = _rings(
        subject, root, places, tests, noise, entries, nodes, answer, failure
    )
    return json.loads(json.dumps(answer))


_NEAR_FILES = 8


def _fold_routes(routes, most=4):
    """Routes as a developer says them: ``9 under /api/articles`` for a
    prefix many share (its first two path parts), the rest by name."""
    def prefix_of(route, parts):
        path = route.split(" ", 1)[1]
        return "/" + "/".join([x for x in path.split("/") if x][:parts])

    by_prefix = {}
    for r in sorted(routes):
        by_prefix.setdefault(prefix_of(r, 2), []).append(r)
    # A prefix most routes share says little: it is split one part deeper.
    for prefix, members in list(by_prefix.items()):
        if len(members) > 4 and len(members) * 2 > len(routes):
            del by_prefix[prefix]
            for r in members:
                by_prefix.setdefault(prefix_of(r, 3), []).append(r)
    parts = []
    for prefix, members in sorted(by_prefix.items(), key=lambda kv: -len(kv[1])):
        parts.append(
            f"{len(members)} under {prefix}" if len(members) > 2 else ", ".join(members)
        )
    return ", ".join(parts[:most]) + (
        f" +{len(parts) - most} more" if len(parts) > most else ""
    )


def _rings(subject, root, places, tests, noise, entries, nodes, answer, failure):
    """The answer the way a developer walks out from a change, a screen
    long: the code that uses the subject directly (by file), the entry
    points where users meet it, and everything farther as a count per
    component, each opened by ``group=``. The engine's lists stay behind
    those calls; nothing here asks to copy them."""
    where = root.get("file") or ""
    if where and root.get("start_line"):
        where += f":{root['start_line']}"
    kind = str(
        root.get("kind")
        or root.get("contract_kind")
        or (root.get("labels") or [""])[0]
        or ""
    ).lower()
    lines = [
        f"{_place_name(root) or subject}"
        + (f"  {where}" if where else "")
        + (f"  ({kind})" if kind else "")
    ]
    near = [
        p
        for p in places
        if p.extra.get("depth") == 1 and not p.generated
    ]
    by_file = {}
    for p in sorted(near, key=lambda p: (p.file or "", p.line or 0)):
        names = by_file.setdefault(p.file, [])
        if p.name == p.file:
            continue
        text = f"{fmt.short_name(p.name) or p.name}" + (f" ({p.line})" if p.line else "")
        if text not in names:
            names.append(text)
    verb = "fail with it" if failure else "use it directly"
    lines += ["", f"NEAR  {len(near)} place(s) in {len(by_file)} file(s) {verb}"]
    for file, names in sorted(by_file.items(), key=lambda kv: -len(kv[1]))[
        :_NEAR_FILES
    ]:
        lines.append(
            f"  {file}"
            + (f": {', '.join(names[:4])}" if names else "")
            + (f" +{len(names) - 4}" if len(names) > 4 else "")
        )
    if len(by_file) > _NEAR_FILES:
        rest = sorted(by_file)[_NEAR_FILES:]
        lines.append(f"  +{len(by_file) - _NEAR_FILES} file(s): {', '.join(rest[:3])}")
    routes, other = [], set()
    for p in places:
        if not p.extra.get("visible") or p.generated:
            continue
        found = re.search(
            r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) (/\S*)", p.outcome or ""
        )
        if found:
            route = f"{found.group(1)} {found.group(2)}"
            if route not in routes:
                routes.append(route)
        else:
            other.add(p.name)
    if routes or other:
        lines += [
            "",
            f"ENTRY POINTS  {len(routes) + len(other)} where users meet it"
            + (f": {_fold_routes(routes)}" if routes else "")
            + (
                f"; {len(other)} more with no caller in the graph"
                if other and routes
                else ""
            ),
        ]
    farther = [p for p in places if (p.extra.get("depth") or 0) > 1 and not p.generated]
    if farther:
        per = {}
        for p in farther:
            per[p.component] = per.get(p.component, 0) + 1
        top = sorted(per.items(), key=lambda kv: -kv[1])
        lines += [
            "",
            f"FARTHER  {len(farther)} place(s) reach it only through the code "
            "above: "
            + ", ".join(f"{c} {n}" for c, n in top[:4])
            + (f" +{len(top) - 4} component(s)" if len(top) > 4 else ""),
        ]
    more = []
    if tests:
        more.append(f"tests {len(tests)}")
    if noise:
        more.append(f"mocks {len(noise)}")
    if answer.get("look_here"):
        more.append(
            f"{len(answer['look_here'])} line(s) name it with no link the graph "
            "holds (group='unlinked')"
        )
    if more:
        lines += ["", "ALSO  " + "; ".join(more)]
    lines += [
        "",
        (
            f"OPEN  getBlastRadius(subject={subject!r}, group=<a component, "
            "'tests', 'mocks' or 'unlinked'>) lists one of these in full"
        ),
    ]
    return "\n".join(lines)


def _cap_lines(lines, limit=None):
    """``lines`` as far as they fit in ``limit`` characters (an answer's
    size), then how many more there are: a listing keeps an answer's size
    as the answer does."""
    limit = limit or _ANSWER_CHARS - 2000
    kept, size = [], 0
    for line in lines:
        size += len(line) + 4
        if size > limit:
            break
        kept.append(line)
    if len(kept) < len(lines):
        files = {line.split(":", 1)[0] for line in lines[len(kept) :]}
        kept.append(
            f"and {len(lines) - len(kept):,} more places in "
            f"{len(files):,} files, named in the paste block of the answer "
            "without a group"
        )
    return kept


# The size an answer keeps near, in characters, and the least its paste
# block gets.
_ANSWER_CHARS = 40000
_PASTE_MIN = 24000
# The least the component groups get when the paste block is long.
_GROUPS_MIN = 6000


# Entry points that run the change for someone: a route, a queue, a job, a
# program.
_STRONG_ENTRIES = ("api", "consumer", "receives_value", "run", "main", "ui")


def _is_noise(info):
    """Whether a place stands in for real code: a test double (the ``mock``
    source role). Code that only logs, counts or traces a value is left out
    earlier by the library it passes the value to (``_observers``), never by
    its own name or folder."""
    return "mock" in source_roles(info.get("file") or "")


def _fit(places, ask, group):
    """The places grouped, as many lines per group as keep the answer near
    ``_LINES`` lines (at least 3 per group), each group's pass-on count with
    a few examples."""
    per_group = fmt.PER_GROUP
    while True:
        shown = fmt.grouped(places, ask=ask, per_group=per_group, group=group)
        lines = sum(len(g["places"]) for g in shown["by_component"])
        if group is not None or lines <= _LINES or per_group <= 3:
            break
        per_group = max(3, min(per_group - 1, per_group * _LINES // lines))
    if group is None:
        hand = defaultdict(list)
        for place in places:
            if not place.generated:
                hand[place.component or "./"].append(place)
        split = fmt._split(hand, per_group)
        for entry in shown["by_component"]:
            passing = sorted(
                (p for p in split.get(entry["component"], ()) if p.passes_on),
                key=_order,
            )
            if passing and isinstance(entry.get("only_pass_it_on"), str):
                entry["only_pass_it_on"] += ", e.g. " + ", ".join(
                    f"{p.name} ({p.where})" for p in passing[:_PASS_EXAMPLES]
                )
        # Past the largest groups, an answer over its size describes a
        # group by its count and its call: paste names every place already.
        if lines > _LINES:
            for entry in shown["by_component"][_GROUPS_DESCRIBED:]:
                if entry["places"] and not entry.get("more"):
                    entry["more"] = (
                        f"{len(entry['places'])} listed by {ask(entry['component'])}"
                    )
                entry["places"] = []
    return shown


# Groups whose first places an answer describes.
_GROUPS_DESCRIBED = 20


def _consequence(places):
    """Files most consequential first, and what happens in each. The
    nearer a file is to the change (fewer links walked from the subject),
    the sooner its behaviour changes and the surer the link: files come by
    their nearest place. At the same distance, a file where users or
    operators see the change (an entry point, a catch) comes first, then
    one where the change crosses into a component, then plumbing. The
    effect is the outcome of the file's first place."""
    best = {}
    for place in places:
        if not place.file or place.generated or place.test:
            continue
        hops = place.extra.get("hops", 99)
        kind = 0 if place.extra.get("visible") else 1 if hops == 0 else 2
        # A file whose nearest place is only the end of the graph (a module
        # that loads, a method nothing calls) says nothing that happens:
        # after every file that does, even where the change crosses into
        # its component there.
        weak = place.extra.get("weak", place.rank // 1000 >= 4)
        key = (
            weak,
            not place.extra.get("acts", True),
            place.extra.get("depth", 99),
            kind,
            hops,
            place.rank,
            place.line or 0,
        )
        if place.file not in best or key < best[place.file][0]:
            best[place.file] = (key, place)
    order = [f for f, _ in sorted(best.items(), key=lambda kv: (kv[1][0], kv[0]))]
    effects = {
        file: _effect(place) for file, (_, place) in best.items() if _effect(place)
    }
    return {"order": order, "effects": effects}


def _effect(place):
    """What happens at a place, briefly: its outcome, or how it is reached,
    and the code on the line the change reaches it on."""
    if place.outcome == _STALE:
        # A direct reader: its mechanism names the data.
        text = f"stale data ({place.mechanism})"
    else:
        text = (place.outcome or place.mechanism or "").replace(
            "works on stale or missing data", "stale data"
        )
    code, where = place.extra.get("code") or (None, None)
    if code and where:
        text += f"; at {where}: `{code}`"
    elif code and place.line:
        text += f"; line {place.line}: `{code}`"
    return text


# The most of a line of code a paste line quotes.
_CODE_CHARS = 100
_CODE_LINES = (
    "UNWIND $pairs AS x "
    "MATCH (n) WHERE elementId(n) = last(split(x.id, '|')) "
    "AND n.source_code IS NOT NULL "
    "WITH x, n, x.line - coalesce(n.source_start_line, n.start_line) AS i "
    "WHERE i >= 0 "
    "WITH x, split(n.source_code, '\\n') AS lines, i "
    "WHERE i < size(lines) "
    "RETURN x.id AS id, lines[i] AS text"
)


# The tables the subject's callers read, directly or through what they call
# (two hops, an interface's implementations included), with the callers
# reaching each.
_SAME_DATA = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH (c)-[:CALLS]->()-[:DISPATCHES_TO*0..1]->(s) "
    "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "AND NOT elementId(c) IN $ids "
    "WITH DISTINCT c "
    # What a caller reads on its own, not through the subject.
    "MATCH path = (c)-[:CALLS|DISPATCHES_TO*0..2]->()-[:READS|READS_COLUMN]->(t) "
    "WHERE (t:DbTable OR t:DbColumn) "
    "AND NONE(n IN nodes(path) WHERE elementId(n) IN $ids) "
    "OPTIONAL MATCH (table:DbTable)-[:HAS_COLUMN]->(t) "
    "WITH coalesce(table, t) AS table, c "
    "RETURN table.qualified_name AS table, table.name AS name, "
    "collect(DISTINCT [elementId(c), coalesce(c.file_path, c.path)]) AS callers"
)
_SAME_DATA_SHOWN = 3
_SUBJECT_CALLERS = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH (c)-[:CALLS]->()-[:DISPATCHES_TO*0..1]->(s) "
    "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "AND NOT elementId(c) IN $ids "
    "RETURN DISTINCT elementId(c) AS id, coalesce(c.file_path, c.path) AS path"
)
# The data a check is about: the table of the model it is a method of (a
# class holding it, or the Go type its receiver is), and the tables it
# reads itself, through at most three calls.
_CHECKED_DATA = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "CALL { WITH s "
    "MATCH (owner)-[:CONTAINS]->(s) WHERE NOT owner:File "
    "RETURN owner "
    "UNION WITH s "
    "MATCH (s)-[:SIGNATURE_USES]->(owner) "
    "WHERE s.name = owner.name + '.' + split(s.name, '.')[-1] "
    "RETURN owner } "
    "MATCH (owner)-[:MAPS_TO]->(t:DbTable) "
    "RETURN t.qualified_name AS table, t.name AS name, 0 AS hops "
    "UNION "
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH path = (s)-[:CALLS|DISPATCHES_TO*0..3]->(x)-[:READS|READS_COLUMN]->(t) "
    "WHERE (t:DbTable OR t:DbColumn) AND x.repo_url = $repo_url "
    "AND x.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (table:DbTable)-[:HAS_COLUMN]->(t) "
    "WITH coalesce(table, t) AS t, min(length(path)) AS hops "
    "RETURN t.qualified_name AS table, t.name AS name, hops"
)


async def _same_data(tx, subject, seeds, repo_url, snapshot_id):
    """``_checked_data`` as the answer's ``same_data`` lines."""
    short = _short_subject(subject)
    return [
        f"{name}: {why}; code reading it without {short}, and where it goes once read: "
        f"getBlastRadius(subject={table!r}, guard={subject!r})"
        for table, name, why in await _checked_data(
            tx, subject, seeds, repo_url, snapshot_id
        )
    ]


# The rows a check loads: its model's table (a class holding it, or the Go
# type its receiver is), else, of the tables it reads itself through at most
# three calls, the nearest, a table it reads whole before one it reads a few
# columns of, then the one it reads the most columns of (the row it loads,
# not the tables it joins for a count or a name).
_LOADED_ROWS = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "CALL { WITH s "
    "MATCH (owner)-[:CONTAINS]->(s) WHERE NOT owner:File "
    "RETURN owner "
    "UNION WITH s "
    "MATCH (s)-[:SIGNATURE_USES]->(owner) "
    "WHERE s.name = owner.name + '.' + split(s.name, '.')[-1] "
    "RETURN owner } "
    "MATCH (owner)-[:MAPS_TO]->(t:DbTable) "
    "RETURN t.qualified_name AS table, t.name AS name, -1 AS hops, "
    "true AS whole, 0 AS columns "
    "UNION "
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH path = (s)-[:CALLS|DISPATCHES_TO*0..3]->(x)-[r:READS|READS_COLUMN]->(d) "
    "WHERE (d:DbTable OR d:DbColumn) AND x.repo_url = $repo_url "
    "AND x.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (owner:DbTable)-[:HAS_COLUMN]->(d) "
    "WITH coalesce(owner, d) AS t, d, length(path) AS hops "
    "RETURN t.qualified_name AS table, t.name AS name, min(hops) AS hops, "
    "any(x IN collect(d:DbTable) WHERE x) AS whole, "
    "count(DISTINCT CASE WHEN d:DbColumn THEN d END) AS columns"
)
# The key columns of rows in other tables that point at a table (a foreign
# key the schema declares: SQL DDL, migrations, ORM schemas): reading them
# by the key reaches that row's data without loading it.
_CHILD_KEYS = (
    "MATCH (p:DbTable {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "qualified_name: $table})<-[r:REFERENCES_TABLE]-(c:DbTable) "
    "WHERE c <> p "
    "MATCH (c)-[:HAS_COLUMN]->(k:DbColumn) "
    "WHERE split(k.name, '.')[-1] IN r.columns "
    "RETURN DISTINCT k.qualified_name AS column, k.name AS name "
    "ORDER BY name"
)


async def _loaded_rows(tx, seeds, repo_url, snapshot_id):
    """``(table, name)`` of the rows the check ``seeds`` loads
    (``_LOADED_ROWS``), or None."""
    rows = await _rows(
        tx, _LOADED_ROWS, ids=sorted(seeds), repo_url=repo_url, snapshot_id=snapshot_id
    )
    if not rows:
        return None
    best = min(
        rows,
        key=lambda r: (r["hops"], not r["whole"], -r["columns"], r["name"] or ""),
    )
    return best["table"], best["name"]


async def _child_keys(tx, table, repo_url, snapshot_id):
    """``[(column, name)]``: the keys of every row pointing at ``table``.
    All of them: a cut by name would drop tables at random, and the
    questions their readers raise are already bounded where they are asked
    (one a reader past ``PEERS_ASKED`` places)."""
    rows = await _rows(
        tx, _CHILD_KEYS, table=table, repo_url=repo_url, snapshot_id=snapshot_id
    )
    return [(r["column"], r["name"]) for r in rows]


async def _checked_data(tx, subject, seeds, repo_url, snapshot_id):
    """``[(table, name, why)]``, at most ``_SAME_DATA_SHOWN``: the data the subject checks (``_CHECKED_DATA``: its model's table,
    what it reads itself) that its callers read too, and the data most of
    its callers go on to read (``_SAME_DATA``), most callers first, and how
    to list the code reaching the same data without the subject: a guarded walk from each table. When the subject
    is a check (a permission, a lookup scoped to a user), that is the code
    reading the data without it; tests are left out."""
    rows = await _rows(
        tx,
        _SAME_DATA,
        ids=sorted(seeds),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    callers = {
        row["id"]
        for row in await _rows(
            tx,
            _SUBJECT_CALLERS,
            ids=sorted(seeds),
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        if not _is_test(row["path"])
    }
    found = []
    for row in rows:
        reach = {ident for ident, path in row["callers"] if not _is_test(path)}
        # Data most of the callers go on to read: the subject is on the way
        # to it, as a check on it would be.
        if len(reach) > 1 and 2 * len(reach) >= len(callers):
            found.append((-len(reach), row["name"] or "", row["table"], len(reach)))
    found.sort()
    short = _short_subject(subject)
    said = {}
    # What the subject checks comes first: its model's table, then what it
    # reads itself, nearest first; then what most of its callers read.
    checked = await _rows(
        tx,
        _CHECKED_DATA,
        ids=sorted(seeds),
        repo_url=repo_url,
        snapshot_id=snapshot_id,
    )
    # Only data two or more of its callers read on their own too: a check
    # guards what is read after it.
    read_after = {
        row["table"]: {i for i, path in row["callers"] if not _is_test(path)}
        for row in rows
    }
    best = {}
    for row in checked:
        if len(read_after.get(row["table"], ())) > 1 and (
            row["table"] not in best or row["hops"] < best[row["table"]]["hops"]
        ):
            best[row["table"]] = row
    for row in sorted(best.values(), key=lambda r: (r["hops"], r["name"] or "")):
        count = len(read_after[row["table"]])
        said[row["table"]] = (
            row["name"],
            (
                f"the table of {short}'s model"
                if row["hops"] == 0
                else f"read by {short} itself"
            )
            + f", read by {count} of the {len(callers)} callers",
        )
    for _, name, table, count in found:
        said.setdefault(table, (name, f"read by {count} of the {len(callers)} callers"))
    return [
        (table, name, why)
        for table, (name, why) in list(said.items())[:_SAME_DATA_SHOWN]
    ]


_CHECK_CODE = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "RETURN coalesce(s.file_path, s.path) AS file, s.source_code AS code"
)
_CHECK_CALLERS = (
    "UNWIND $ids AS id MATCH (c)-[r:CALLS]->(s) WHERE elementId(s) = id "
    "AND c.source_code IS NOT NULL AND r.line IS NOT NULL "
    "RETURN coalesce(c.file_path, c.path) AS file, c.source_code AS code, "
    "c.start_line AS start, collect(DISTINCT r.line) AS lines, "
    "collect(DISTINCT s.name) AS names, "
    "collect(DISTINCT s.signature) AS signatures LIMIT $limit"
)
_WRITES_DATA = (
    "UNWIND $ids AS id MATCH (s)-[:WRITES|WRITES_COLUMN]->() "
    "WHERE elementId(s) = id RETURN id LIMIT 1"
)
_READS_DATA = (
    "UNWIND $ids AS id MATCH (s)-[:READS|READS_COLUMN]->() "
    "WHERE elementId(s) = id RETURN id LIMIT 1"
)
# Data or fields the declarations, or code they call a few calls down,
# write: work of their own beside any check.
_DOES_WORK = (
    "UNWIND $ids AS id MATCH (s) WHERE elementId(s) = id "
    "MATCH (s)-[:CALLS*0..2]->(w)-[:WRITES|WRITES_COLUMN|WRITES_FIELD]->() "
    "RETURN id LIMIT 1"
)


async def _calls_only_checks(tx, ids, exclude, repo_url, snapshot_id):
    """Whether checking is all the work of ``ids``: neither they nor code
    they call a few calls down write data or set a field (an updater
    filling in a record, a save), so what else they call only reads or
    resolves what the check decides on."""
    return not await _rows(tx, _DOES_WORK, ids=ids)


# Callers read for whether they branch on the declaration's answer.
_CHECK_CALLERS_READ = 300
# The calls a declaration's own code makes, by callee: read for whether it
# branches on another check's answer and passes it on.
_CHECK_CALLEES = (
    "UNWIND $ids AS id MATCH (s)-[r:CALLS]->(t) WHERE elementId(s) = id "
    "AND NOT elementId(t) IN $ids AND r.line IS NOT NULL "
    "AND s.source_code IS NOT NULL "
    "RETURN elementId(t) AS callee, t.name AS name, t.signature AS signature, "
    "coalesce(s.file_path, s.path) AS file, s.source_code AS code, "
    "s.start_line AS start, collect(DISTINCT r.line) AS lines LIMIT $limit"
)
_CHECK_CALLEES_READ = 40


async def _is_check(tx, seeds, exclude, repo_url, snapshot_id, passed_on=True):
    """Why the declarations ``seeds`` are a check, or None: they can stop
    the code that runs them, or that code decides on their answer. Applied
    as a decorator or middleware (``_guard_applied``); or, for code that
    writes no data, their own code raises, throws, panics or asserts on a
    condition other than a missing value it looked up itself
    (``result_use.stops_its_caller``), or a caller branches on what a call
    to them answers, not on whether it failed (``result_use.tests_result``).
    Or it passes another check's answer on (``passed_on``): its own code
    branches on what a call to a check answers, and its callers test its
    result, if only for a failure (``err != nil``, ``is None``), since its
    failure is that check's denial. Code that only reads or shapes data
    (a formatter, a loader) is none of these, so changing it changes no
    one's access to the data."""
    from ..analysis.tools.tree_sitter.result_use import (
        lets_failure_through,
        stops_its_caller,
        tests_result,
    )

    ids = sorted(seeds)
    if await _applied_to_handlers(tx, ids, repo_url, snapshot_id):
        return "applied before the code it guards"
    # A check decides whether its caller goes on; code that writes data
    # (seeds, creates, updates) does work of its own, whatever it raises.
    if await _rows(tx, _WRITES_DATA, ids=ids):
        return None
    lookup = bool(await _rows(tx, _READS_DATA, ids=ids))
    for row in await _rows(tx, _CHECK_CODE, ids=ids):
        if stops_its_caller(row["file"] or "", row["code"] or "", lookup=lookup):
            return "can stop its caller"
    for row in await _rows(tx, _CHECK_CALLERS, ids=ids, limit=_CHECK_CALLERS_READ):
        if exclude and _is_test(row["file"]):
            continue
        if tests_result(
            row["file"] or "",
            row["code"] or "",
            row["start"],
            row["lines"],
            [n for n in row["names"] if n],
            stops=True,
            callee_signatures=[g for g in row["signatures"] if g],
        ):
            return "its callers branch on its answer"
    if not passed_on:
        return None
    callers = only_checks = None
    for row in await _rows(tx, _CHECK_CALLEES, ids=ids, limit=_CHECK_CALLEES_READ):
        if not row["name"]:
            continue
        # Its own code stops on the callee's answer, a failure among it
        # (``if err := check(...); err != nil { return err }``), or lets
        # what the callee raises or throws stop it too (a call outside any
        # try): either way the callee's denial is its own.
        args = (
            row["file"] or "",
            row["code"] or "",
            row["start"],
            row["lines"],
            [row["name"]],
        )
        thrown = lets_failure_through(*args)
        signatures = [row["signature"]] if row["signature"] else []
        if not tests_result(*args, stops=True, callee_signatures=signatures):
            if not (tests_result(*args, failures=True, stops=True) or thrown):
                continue
            # Code handing a failure on as it goes, or letting it fly, is a
            # check only when checking is all its work: every code of the
            # repository it calls is a check. Code going on to do work of
            # its own (an updater saving through a model, a handler) is not,
            # however its writes are reached.
            if only_checks is None:
                only_checks = await _calls_only_checks(
                    tx, ids, exclude, repo_url, snapshot_id
                )
            if not only_checks:
                continue
            passes_failure = True
        else:
            passes_failure = False
        reason = await _is_check(
            tx, {row["callee"]: {}}, exclude, repo_url, snapshot_id, passed_on=False
        )
        if not reason:
            continue
        # A denial thrown through stops every caller with it, tested or
        # not; one handed back as a result is a denial only where callers
        # test it.
        if thrown and passes_failure and reason == "can stop its caller":
            return f"lets the denial of {row['name']}, a check, through"
        if callers is None:
            callers = await _rows(
                tx, _CHECK_CALLERS, ids=ids, limit=_CHECK_CALLERS_READ
            )
            callers = [
                c
                for c in callers
                if not (exclude and _is_test(c["file"]))
                and tests_result(
                    c["file"] or "",
                    c["code"] or "",
                    c["start"],
                    c["lines"],
                    [n for n in c["names"] if n],
                    failures=True,
                    stops=True,
                )
            ]
        if callers:
            return f"passes on the answer of {row['name']}, a check"
    return None


# The callers of declarations, with what each call hands every parameter
# (``value_from``) and its receiver (``receiver_from``): read to follow
# the callers that hand a check's arguments on. ``dispatched``: the call
# runs the declaration through an interface it implements.
_PASSING_CALLERS = (
    "UNWIND $ids AS id "
    "MATCH (t) WHERE elementId(t) = id "
    "CALL (t) { "
    "MATCH (c:Symbol)-[r:CALLS]->(t) RETURN c, r, false AS dispatched "
    "UNION "
    "MATCH (c:Symbol)-[r:CALLS]->(:Symbol)-[:DISPATCHES_TO]->(t) "
    "RETURN c, r, true AS dispatched } "
    "WITH t, c, r, dispatched "
    "WHERE c.repo_url = $repo_url AND c.snapshot_id = $snapshot_id "
    "AND (r.value_from IS NOT NULL OR r.receiver_from IS NOT NULL) "
    "RETURN elementId(t) AS target, t.qualified_name AS changed, "
    "t.name AS target_name, dispatched, "
    "elementId(c) AS dependent, r.line AS line, r.value_from AS value_from, "
    "r.receiver_from AS receiver_from, r.evidence_type AS evidence, "
    "r.rule_id AS rule, "
    "c {.qualified_name, .name, .kind, file: coalesce(c.file_path, c.path), "
    ".start_line, file_node: false, contract: false, contract_kind: null} AS node "
    "ORDER BY target, node.qualified_name, line, dispatched"
)
# The type that declares a member: the symbol named the member's owner
# (``Type`` of ``Type.member``) that contains it or that it takes (a Go
# receiver).
_MEMBER_OWNERS = (
    "UNWIND $members AS m "
    "MATCH (t) WHERE elementId(t) = m.id "
    "MATCH (o:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "name: m.owner}) "
    "WHERE (o)-[:CONTAINS]->(t) OR (t)-[:SIGNATURE_USES|USES_TYPE]->(o) "
    "RETURN DISTINCT m.id AS member, elementId(o) AS owner"
)
# Which of the callers use which of the types (in their signature or
# body).
_USES_TYPES = (
    "UNWIND $pairs AS p "
    "MATCH (c) WHERE elementId(c) = p.caller "
    "MATCH (o) WHERE elementId(o) IN p.types "
    "AND (c)-[:SIGNATURE_USES|USES_TYPE]->(o) "
    "RETURN DISTINCT p.caller AS caller"
)
# How many callers the walk of a check's passed-on callers reads at most.
_PASSED_ON_NODES = 20000


async def passed_on_callers(
    tx, ids, repo_url, snapshot_id, *, exclude=True, max_depth=30
):
    """The callers a check's decision reaches through what they hand it,
    nearest first: ``[level 1 rows, level 2 rows, ...]``, each row a
    caller first met at that level (``target`` the declaration it calls,
    ``dependent`` the caller). A caller is met when a call of it hands a
    declaration of the walk one of the arguments that declaration takes on
    (``value_from`` at those positions, the receiver by
    ``receiver_from``): it picks what is checked, so the decision is about
    what it holds. The walk goes on above a caller only through what it
    hands on from its own parameters (a ``pN`` token); a caller that picks
    the value itself (a literal, a lookup of its own) is met and ends the
    path. A check (``ids``) is asked about every argument it takes. Test
    code is left out with ``exclude``.

    A call through an interface runs the declaration only when the value
    behind the interface is of the declaration's type: above such a call,
    a caller is met only if it uses that type, so a generic handler's
    callers for other types are not."""
    wanted = {node: None for node in ids}
    typed = {}
    seen = set(ids)
    levels, frontier = [], sorted(ids)
    while frontier and len(levels) < max_depth and len(seen) < _PASSED_ON_NODES:
        rows = []
        for start in range(0, len(frontier), 2000):
            rows += await _rows(
                tx,
                _PASSING_CALLERS,
                ids=frontier[start : start + 2000],
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
        rows = [r for r in rows if not (exclude and _is_test(r["node"].get("file")))]
        owners = await _member_types(
            tx,
            {r["target"]: r["target_name"] for r in rows if r["dispatched"]},
            repo_url,
            snapshot_id,
        )
        using = await _callers_using(
            tx,
            {
                r["dependent"]: typed[r["target"]]
                for r in rows
                if not r["dispatched"] and typed.get(r["target"])
            },
        )
        level, handed, kinds = {}, {}, {}
        for row in rows:
            caller, target = row["dependent"], row["target"]
            if row["dispatched"]:
                types = owners.get(target)
                if not types:
                    continue
            else:
                types = typed.get(target)
                if types and caller not in using:
                    continue
            want = wanted.get(target)
            entries = list(row["value_from"] or ())
            if row["receiver_from"] and (want is None or "r" in want):
                entries.append("r:" + str(row["receiver_from"]))
            picked, passes = False, set()
            for entry in entries:
                position, _, tokens = str(entry).partition(":")
                if want is not None and position not in want and position != "*":
                    continue
                found = [t for t in tokens.split(",") if t]
                passes |= {t[1:] for t in found if t.startswith("p")}
                picked = picked or bool(found)
            if not picked:
                continue
            if passes:
                handed.setdefault(caller, set()).update(passes)
                kinds.setdefault(caller, []).append(types)
            if caller not in seen and caller not in level:
                level[caller] = row
        for caller in level:
            seen.add(caller)
        frontier = []
        for caller, positions in handed.items():
            if caller in ids:
                continue
            # A caller reached by a path with no type to keep to keeps to
            # none.
            types = (
                None
                if any(not t for t in kinds[caller])
                else set().union(*kinds[caller])
            )
            had = wanted.get(caller, set())
            new = positions - had
            if caller in typed and typed[caller] is not None:
                if types is None or types - typed[caller]:
                    new = positions
            if new:
                wanted[caller] = had | positions
                typed[caller] = (
                    None
                    if types is None or (caller in typed and typed[caller] is None)
                    else (typed.get(caller) or set()) | types
                )
                frontier.append(caller)
        frontier.sort()
        if level:
            levels.append([level[c] for c in sorted(level)])
    return levels


async def _member_types(tx, members, repo_url, snapshot_id):
    """``{member id: {type id}}``: the type that declares each member."""
    asked = [
        {"id": member, "owner": name.rsplit(".", 1)[0]}
        for member, name in members.items()
        if name and "." in name
    ]
    owners = {}
    for start in range(0, len(asked), 2000):
        for row in await _rows(
            tx,
            _MEMBER_OWNERS,
            members=asked[start : start + 2000],
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        ):
            owners.setdefault(row["member"], set()).add(row["owner"])
    return owners


async def _callers_using(tx, wanted):
    """The callers in ``wanted`` (``{caller: {type id}}``) that use one of
    their types."""
    pairs = [{"caller": c, "types": sorted(t)} for c, t in wanted.items()]
    found = set()
    for start in range(0, len(pairs), 2000):
        for row in await _rows(tx, _USES_TYPES, pairs=pairs[start : start + 2000]):
            found.add(row["caller"])
    return found


async def check_exits(
    service,
    check,
    repo_url,
    *,
    snapshot_id,
    max_depth=30,
    max_nodes=20000,
    timeout=30,
    exclude_tests=True,
    stated=False,
):
    """Where the data a check guards leaves the code without it.

    ``check`` names a declaration, or is a list of them changed together
    (the checks one step changes): guarded together, any of them counts. The data it guards is what ``same_data``
    names for it (its model's table, the tables it reads that its callers
    read too). For each, the guarded walk from the data that stops at the
    check, and the unguarded walk that follows the value read from it, give
    the ways out of the code holding it (``_goes_out``). Answers
    ``{"data": [names], "exits": [...], "after": n, "logged": n}``: ``exits`` are the
    ways out that skip the check (each a dict as ``_goes_out`` fills
    ``found``, with ``data``, the name of the data it holds), ``after`` the
    count of ways out that run after it, ``logged`` the count of those
    skipping it only into logs, metrics or traces (a check decides who may
    see the data, not what the code records of it), ``check`` why the
    declaration is a check (``_is_check``). Empty when it is not one or
    guards no data. Each check and each piece of data is read on its own,
    under ``timeout``: ``unread`` names those the database could not read in
    time, and the rest still answer. The same in every language: it reads
    only the graph's calls, reads, writes, replies and value hops.

    ``stated``: a plan step says the declarations gain or change a check,
    so they guard what they read even where their code does not check yet
    (a check being added). Rows of other tables that point at a guarded
    table (a foreign key the schema declares) are its data too: code that
    reads them by that key, without the check, reaches what the check
    guards without loading the guarded row (``_CHILD_KEYS``)."""
    # The walks read only the snapshot: nodes read once are not read again,
    # by this check or any later one on the same snapshot.
    with _snapshot_reads(service, repo_url, snapshot_id):
        return await _check_exits(
            service,
            check,
            repo_url,
            snapshot_id=snapshot_id,
            max_depth=max_depth,
            max_nodes=max_nodes,
            timeout=timeout,
            exclude_tests=exclude_tests,
            stated=stated,
        )


@contextlib.contextmanager
def _snapshot_reads(service, repo_url, snapshot_id):
    """Reads within keep what each node gave (``_SNAPSHOT_ROWS``), for this
    database and snapshot: the walks read the snapshot's own nodes and
    links only (a plan's layers keep theirs apart, as ``LAYER_`` links),
    which a snapshot never changes once indexed."""
    try:
        by_snapshot = _SNAPSHOT_KEPT.setdefault(service, {})
    except TypeError:  # no database to keep rows for
        yield
        return
    token = _SNAPSHOT_ROWS.set(by_snapshot.setdefault((repo_url, snapshot_id), {}))
    try:
        yield
    finally:
        _SNAPSHOT_ROWS.reset(token)


_SNAPSHOT_KEPT = weakref.WeakKeyDictionary()


def _export_rows(service, repo_url, snapshot_id, marker):
    """The rows kept per node for one snapshot (``snapshot_store``), reads
    still running left out."""
    memo = _SNAPSHOT_KEPT.get(service, {}).get((repo_url, snapshot_id))
    if not memo:
        return None
    return {k: v for k, v in list(memo.items()) if not isinstance(v, asyncio.Future)}


def _restore_rows(service, repo_url, snapshot_id, marker, held):
    memo = _SNAPSHOT_KEPT.setdefault(service, {}).setdefault(
        (repo_url, snapshot_id), {}
    )
    for key, rows in held.items():
        memo.setdefault(key, rows)


def _export_cached(service, repo_url, snapshot_id, marker):
    """The facts read once for one snapshot (``snapshot_cached``)."""
    out = {}
    for key, held in list(_SNAPSHOT_CACHE.items()):
        if key[:4] != (repo_url, snapshot_id, *marker) or not held.done():
            continue
        if held.cancelled() or held.exception() is not None:
            continue
        value = held.result()
        # A memory that still grows is written as it is now.
        out[key[4]] = dict(value) if type(value) is dict else value
    return out


def _restore_cached(service, repo_url, snapshot_id, marker, held):
    loop = asyncio.get_running_loop()
    for name, value in held.items():
        key = (repo_url, snapshot_id, *marker, name)
        if key not in _SNAPSHOT_CACHE:
            future = loop.create_future()
            future.set_result(value)
            _SNAPSHOT_CACHE[key] = future


snapshot_store.register("rows per node", _export_rows, _restore_rows)
snapshot_store.register("snapshot facts", _export_cached, _restore_cached)


async def _check_exits(
    service,
    check,
    repo_url,
    *,
    snapshot_id,
    max_depth,
    max_nodes,
    timeout,
    exclude_tests,
    stated,
):
    unread = []

    async def each(read, what):
        # Each check and each piece of data is read in a transaction of its
        # own: one the database cannot read in time is named in ``unread``
        # and the others still answer.
        try:
            return await _in_read(service, call_budget.limit(timeout), read)
        except Exception as error:
            if not timed_out(error):
                raise
            unread.append(what)
            return None

    # Each named declaration that is a check (``_is_check``) guards; the
    # rest of a step's code (a loader beside the check) does not.
    seeds, guards, why = {}, [], None
    # The declarations that check today, whatever a step says.
    checked_before = []
    for name in [check] if isinstance(check, str) else list(check):

        async def read_check(tx, name=name):
            await service._marker(tx, repo_url, snapshot_id)
            root, found = await _seeds(tx, name, repo_url, snapshot_id)
            if root.get("contract") or root.get("file_node"):
                return None
            reason = await _is_check(tx, found, exclude_tests, repo_url, snapshot_id)
            if reason is not None:
                checked_before.append(root.get("qualified_name") or name)
            elif stated:
                reason = "a step says it checks"
            return None if reason is None else (root, found, reason)

        got = await each(read_check, _short_subject(name))
        if got is None:
            continue
        root, found, reason = got
        why = why or reason
        seeds.update(found)
        guards.append(root.get("qualified_name") or name)
    empty = {"data": [], "exits": [], "after": 0, "logged": 0, "check": None}
    if not guards:
        return {**empty, "unread": unread} if unread else empty
    qualified = guards[0]

    async def read_tables(tx):
        found = await _checked_data(tx, qualified, seeds, repo_url, snapshot_id)
        loaded = await _loaded_rows(tx, seeds, repo_url, snapshot_id)
        if loaded is None:
            return found
        table, name = loaded
        if stated and table not in {t for t, _, _ in found}:
            # A check being added guards the rows it loads before any
            # caller reads them on its own.
            found = [(table, name, None), *found]
        # Rows pointing at the checked rows come first: a place reading
        # both is named for the key it reads them by.
        return [
            (column, f"{key} (rows of {name})", "child")
            for column, key in await _child_keys(tx, table, repo_url, snapshot_id)
        ] + found

    tables = await each(read_tables, "the data it checks") or []
    exits, seen, after, logged, names = [], set(), 0, 0, []
    # Key columns of rows pointing at the checked rows: the code reading
    # them by a key it is given is found by where that key comes from
    # (``planning.loop._child_reads``), not by where the column's data
    # flows.
    children = []
    for table, name, why in tables:
        if why == "child":
            children.append({"column": table, "key": name.split(" ", 1)[0]})
            continue

        async def read_ways(tx, table=table):
            stops = await _guard_stops(
                tx,
                guards,
                table,
                repo_url,
                snapshot_id,
                max_depth,
                max_nodes,
                exclude_tests,
                None,
            )
            # The walk following the value read from the table stops at no
            # guard: it is the same for every check guarding the table, and
            # is read once per database and snapshot.
            walked = _TABLE_WALKS.setdefault(service, {})
            key = (repo_url, snapshot_id, table, max_depth, max_nodes, exclude_tests)
            guarded, out = {}, walked.get(key)
            walks = [(guarded, stops, None)]
            if out is None:
                out = {}
                walks.append((out, None, False))
            for trace, walk_stops, failure in walks:
                await _walk(
                    tx,
                    table,
                    repo_url,
                    snapshot_id,
                    max_depth,
                    max_nodes,
                    0,
                    exclude_tests,
                    1,
                    None,
                    0,
                    "entry_points",
                    failure,
                    walk_stops,
                    reached_only=True,
                    trace=trace,
                )
            if len(walks) > 1:
                walked[key] = out
            found = []
            await _goes_out(
                tx,
                stops,
                out,
                guarded,
                exclude_tests,
                repo_url,
                snapshot_id,
                found=found,
            )
            return found

        found = await each(read_ways, name)
        if found is None:
            continue
        names.append(name)
        for way in found:
            if way["after"] is not None:
                after += 1
                continue
            if way["kind"] == "observability":
                # A log line, metric or trace: the check decides who may see
                # the data, not what the code records of it.
                logged += 1
                continue
            key = (way["node"], way["said"])
            if key in seen:
                continue
            seen.add(key)
            exits.append({**way, "data": name})
    answer = {
        "data": names,
        "exits": exits,
        "after": after,
        "logged": logged,
        "check": why,
        "checks": guards,
        "checked_before": checked_before,
        "children": children,
    }
    if unread:
        answer["unread"] = unread
    return answer


# Unguarded walks from a table (``check_exits``), per database.
_TABLE_WALKS = weakref.WeakKeyDictionary()


def timed_out(error):
    """Whether the database ended a read for running past its time limit."""
    return "TransactionTimedOut" in str(getattr(error, "code", "") or "")


_ENTRY_CHAIN = (
    "MATCH (e {repo_url: $repo_url, snapshot_id: $snapshot_id, file_path: $file}) "
    "WHERE e.start_line IS NOT NULL AND e.start_line <= $line "
    "AND coalesce(e.end_line, e.start_line) >= $line AND e.kind IN $kinds "
    "WITH e ORDER BY coalesce(e.end_line, e.start_line) - e.start_line LIMIT 1 "
    "MATCH (e)-[:CALLS*0..6]->(n) "
    "WHERE n.repo_url = $repo_url AND n.snapshot_id = $snapshot_id "
    "RETURN DISTINCT elementId(e) AS entry, elementId(n) AS id LIMIT 5000"
)
_ENTRY_KINDS = ["Function", "Method", "Constructor", "StaticMethod"]
# A route registered with its handler written in place: the file serves it
# at that line, past the middleware that route runs.
_ROUTE_AT = (
    "MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: $file})"
    "-[k:HANDLES|CONSUMES]->() "
    "WHERE $line >= k.line AND $line <= coalesce(k.end_line, k.line) "
    "RETURN elementId(f) AS entry, coalesce(k.middleware, []) AS middleware"
)


async def check_on_path(
    service, check, file, line, repo_url, *, snapshot_id, lost=(), timeout=20
):
    """Whether the declaration ``check`` still checks what the entry at
    ``file:line`` takes: ``(True, why)`` when the graph finds it, it is a
    check (``_is_check``), it is none of ``lost`` (element ids of checks a
    plan takes away), and it runs on the entry's path: the entry or
    code it calls (a few calls deep) calls it, or it is applied to one of
    them as a decorator or middleware. Otherwise ``(False, why not)``. The
    same in every language: only calls, decorators and middleware links.
    A third value says what was found: ``entry`` (the entry's element id),
    ``ids`` (the check's) and ``called`` (False when it is only applied)."""

    async def read(tx):
        _, found = await _seeds(tx, check, repo_url, snapshot_id)
        facts = {"ids": sorted(found), "entry": None, "called": False}
        if not found:
            return False, f"the graph holds no declaration named {check}", facts
        if set(found) & set(lost):
            return False, f"{check} is a check the plan takes away", facts
        reason = await _is_check(tx, found, True, repo_url, snapshot_id)
        if reason is None:
            return (
                False,
                f"{check} is not a check: nothing it does can stop its caller, "
                "and no caller acts on its answer",
                facts,
            )
        rows = await _rows(
            tx,
            _ENTRY_CHAIN,
            file=file,
            line=line,
            kinds=_ENTRY_KINDS,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
        chain = {r["id"] for r in rows}
        facts["entry"] = rows[0]["entry"] if rows else None
        if not rows:
            routes = await _rows(
                tx,
                _ROUTE_AT,
                file=file,
                line=line,
                repo_url=repo_url,
                snapshot_id=snapshot_id,
            )
            names = {n.get("qualified_name") for n in found.values()}
            if any(names & set(r["middleware"]) for r in routes):
                return True, f"{check} ({reason}) is this route's middleware", facts
        if set(found) & chain:
            facts["called"] = True
            return True, f"{check} ({reason}) runs on this path", facts
        ids = sorted(found)
        guarded = set(await _guard_decorated(tx, ids, repo_url, snapshot_id))
        guarded |= set(await _guard_middleware(tx, ids, repo_url, snapshot_id))
        guarded |= set(await _guard_wrapped(tx, ids, repo_url, snapshot_id))
        if guarded & chain:
            return True, f"{check} ({reason}) is applied on this path", facts
        return (
            False,
            f"{check} does not run on this path: neither the code taking the "
            "input nor what it calls runs it, and it is applied to none of them",
            facts,
        )

    return await _in_read(service, timeout, read)


async def _in_read(service, timeout, read):
    """``read(tx)`` in a read transaction of its own. Its rollback never
    hides the read's own error: a transaction the database ended for its
    time limit is closed already."""
    async with service.driver.session(
        database=service.database,
        default_access_mode="READ",
        notifications_min_severity="OFF",
    ) as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            return await read(tx)
        finally:
            try:
                await tx.rollback()
            except Exception:  # noqa: BLE001 - already closed by the database
                pass


def _short_subject(subject):
    parts = str(subject).split("::")
    return parts[-2] if len(parts) > 2 else str(subject)


async def _wrappers(tx, nodes, parent):
    """The places that call a method and are themselves one of the methods
    it dispatches to, or implement the same interface method as it: a
    wrapper (a cache, decorator or authorization layer) delegating to the
    next implementation, reached through the interface method or, where
    the call graph resolves the delegation, straight from the method it
    calls. It is where the changed method's behaviour is wrapped, not a
    caller that only passes it on. By place: whether it implements the
    method it calls (else a method of the same interface)."""
    pairs = [
        {"node": node, "target": hop[0]}
        for node, hop in parent.items()
        if hop[1] == "CALLS" and node in nodes and hop[0] in nodes
    ]
    found = {}
    for start in range(0, len(pairs), 2000):
        rows = await _rows(
            tx,
            "UNWIND $pairs AS pair "
            "MATCH (t) WHERE elementId(t) = pair.target "
            "MATCH (n) WHERE elementId(n) = pair.node "
            "WITH pair, t, n, EXISTS { (t)-[:DISPATCHES_TO]->(n) } AS direct "
            "WHERE direct OR EXISTS { "
            "MATCH (i)-[:DISPATCHES_TO]->(t) WHERE (i)-[:DISPATCHES_TO]->(n) } "
            "RETURN pair.node AS node, direct",
            pairs=pairs[start : start + 2000],
        )
        found.update((row["node"], row["direct"]) for row in rows)
    return found


async def _code_lines(tx, nodes, depth, parent):
    """{node: (the source text of the line the change reaches it on, None)}
    for the places of an answer, trimmed to ``_CODE_CHARS``. Where that
    line is not in the place itself but in the code that hands it the
    value (the call that passes it, the statement that stores it), the
    text is that line's, with its ``file:line`` in place of None."""
    lines = {
        node: parent[node][2]
        for node, info in nodes.items()
        if depth.get(node)
        and node in parent
        and isinstance(parent[node][2], int)
        and not info.get("contract")
        and not info.get("file_node")
    }

    async def texts(pairs):
        found = {}
        for start in range(0, len(pairs), 2000):
            for row in await _rows(tx, _CODE_LINES, pairs=pairs[start : start + 2000]):
                text = " ".join((row["text"] or "").split())
                if text:
                    if len(text) > _CODE_CHARS:
                        text = text[: _CODE_CHARS - 3].rstrip() + "..."
                    found[row["id"]] = text
        return found

    own = await texts([{"id": n, "line": line} for n, line in lines.items()])
    code = {node: (text, None) for node, text in own.items()}
    rest = [n for n in lines if n not in own and parent[n][0] in nodes]
    if rest:
        handed = await texts(
            [{"id": f"{n}|{parent[n][0]}", "line": lines[n]} for n in rest],
        )
        for key, text in handed.items():
            node, target = key.split("|", 1)
            file = nodes[target].get("file")
            if file:
                code[node] = (text, f"{file}:{lines[node]}")
    return code


def _order(place):
    return (place.file or "", place.line or 0, place.name)


def _fake(info, components):
    """A stand-in place for counting: its file and component."""
    file = info.get("file")
    return fmt.Place(file, None, "", "", component=components.get(file, "./"))


# The "via" layer: declarations up to this many code hops from the change,
# at most this many listed.
_VIA_HOPS = 3
_VIA_LISTED = 40


class _View:
    """The answer: counts, groups of entry points with examples, and
    components, or one group's entry points."""

    def __init__(self, nodes, depth, parent, owners, components):
        self.nodes, self.depth, self.parent = nodes, depth, parent
        self.owners, self.components = owners, components
        self.shown = set()

    def component(self, node):
        return self.components.get(self.nodes[node].get("file"), "?")

    def group_key(self, kind, node):
        """(where, header) of the group an entry point belongs to."""
        info = self.nodes[node]
        if kind not in _BY_OWNER:
            return (None, self.component(node)), None
        owner = self.owners.get(node)
        if owner is not None:
            return (owner["name"], owner["file"]), _header(owner)
        name = info.get("name") or ""
        if "." in name and not name.startswith(("describe(", "it(", "test(")):
            return (name.rsplit(".", 1)[0], info.get("file")), None
        return (None, info.get("file") or "?"), None

    def caught_at(self, node):
        """The declaration on ``node``'s chain that handles a failure of the
        change (a try with a catch or except clause around its call, or a
        promise ``.catch``), nearest the change; None when the failure
        reaches ``node``."""
        found = None
        while node in self.parent:
            hop = self.parent[node]
            if len(hop) > 4 and hop[4]:
                found = node
            node = hop[0]
        return found

    def via(self, entries, hops=_VIA_HOPS, limit=_VIA_LISTED):
        """The code between the change and its entry points: each
        declaration one to ``hops`` code hops from the change (contracts on
        the way are not hops) that is not itself an entry point, with how
        many entry points reach the change through it. The most used of
        each hop are listed, nearest first."""
        entry_nodes = {node for _, _, node in entries}
        through = defaultdict(int)
        for node in entry_nodes:
            seen = set()
            current = self.parent.get(node, (None,))[0]
            while current is not None and current not in seen:
                seen.add(current)
                through[current] += 1
                current = self.parent.get(current, (None,))[0]
        hop = {}

        def code_hops(node):
            if node not in hop:
                chain, current = [], node
                while current in self.parent and current not in hop:
                    chain.append(current)
                    current = self.parent[current][0]
                base = hop.get(current, 0)
                for n in reversed(chain):
                    base += 0 if self.nodes[n].get("contract") else 1
                    hop[n] = base
            return hop.get(node, 0)

        found = [
            (code_hops(n), -count, _short(self.nodes[n]))
            for n, count in through.items()
            if self.depth.get(n)
            and n not in entry_nodes
            and not self.nodes[n].get("contract")
            and 1 <= code_hops(n) <= hops
        ]
        # The most used of each hop in turn, so the first hop's many users
        # do not crowd out the wrappers further up.
        by_hop = defaultdict(list)
        for item in sorted(found):
            by_hop[item[0]].append(item)
        chosen, rank = [], 0
        while len(chosen) < limit and any(rank < len(v) for v in by_hop.values()):
            for h in sorted(by_hop):
                if rank < len(by_hop[h]) and len(chosen) < limit:
                    chosen.append(by_hop[h][rank])
            rank += 1
        listed = [
            {"at": name, "hop": h, "entry_points": -count}
            for h, count, name in sorted(chosen)
        ]
        return listed, len(found) - len(listed)

    def item(self, kind, label, node, in_file=False):
        """An entry point and its chain. In a group of one file, the line
        says where it is (the chain starts with its name)."""
        info = self.nodes[node]
        if in_file and self.depth[node] and info.get("start_line") is not None:
            item = {"line": info["start_line"], "hops": self.depth[node]}
        else:
            item = {"entry": _short(info), "hops": self.depth[node]}
        if label:
            item["serves"] = label
        if self.depth[node]:
            item["chain"] = _chain(node, self.nodes, self.parent, self.shown)
        caught = self.caught_at(node)
        if caught is not None:
            item["caught_at"] = _hop_name(self.nodes[caught])
        return item

    def groups(self, entries):
        """Groups in role order, the larger first, with readable unique ids."""
        grouped = {}
        for kind, label, node in entries:
            where, header = self.group_key(kind, node)
            owner, place = where
            group = grouped.setdefault(
                (kind, where),
                {"role": kind, "owner": owner, "where": place, "members": []},
            )
            if header:
                group["header"] = header
            group["members"].append((kind, label, node))
        order = {kind: i for i, kind in enumerate(KINDS)}
        ordered = sorted(
            grouped.values(),
            key=lambda g: (
                order[g["role"]],
                -len(g["members"]),
                g["owner"] or "",
                g["where"],
            ),
        )
        taken = set()
        for group in ordered:
            short = group["owner"] or group["where"]
            ident = f"{group['role']}:{short}"
            n = 2
            while ident in taken:
                ident, n = f"{group['role']}:{short}#{n}", n + 1
            taken.add(ident)
            group["id"] = ident
            group["members"].sort(
                key=lambda e: (
                    self.depth[e[2]],
                    self.nodes[e[2]].get("file") or "",
                    self.nodes[e[2]].get("start_line") or 0,
                )
            )
        return ordered

    def group_component(self, group):
        """The component holding most of a group's entry points."""
        counts = defaultdict(int)
        for _, _, node in group["members"]:
            counts[self.component(node)] += 1
        return max(sorted(counts), key=lambda c: counts[c])

    def by_component(self, entries):
        code = [
            n
            for n in self.depth
            if self.depth[n] > 0 and not self.nodes[n].get("contract")
        ]
        table = defaultdict(
            lambda: {"dependents": 0, "files": set(), "entry_points": defaultdict(int)}
        )
        for n in code:
            row = table[self.component(n)]
            row["dependents"] += 1
            row["files"].add(self.nodes[n].get("file"))
        for kind, _, node in entries:
            table[self.component(node)]["entry_points"][kind] += 1
        order = {kind: i for i, kind in enumerate(KINDS)}
        rows = [
            {
                "id": "component:" + name,
                "dependents": row["dependents"],
                "files": len(row["files"]),
                "entry_points": dict(
                    sorted(row["entry_points"].items(), key=lambda kv: order[kv[0]])
                ),
            }
            for name, row in table.items()
        ]
        rows.sort(
            key=lambda r: (-r["dependents"], -sum(r["entry_points"].values()), r["id"])
        )
        return rows

    def answer(
        self, root, seeds, entries, completeness, max_entries, max_groups, group, offset
    ):
        nodes, depth = self.nodes, self.depth
        code = [n for n in depth if depth[n] > 0 and not nodes[n].get("contract")]
        by_depth = defaultdict(int)
        for n in code:
            by_depth[depth[n]] += 1
        files = {nodes[n].get("file") for n in code if nodes[n].get("file")}
        counts = defaultdict(int)
        for kind, _, _ in entries:
            counts[kind] += 1
        groups = self.groups(entries)
        components = self.by_component(entries)
        answer = {
            "subject": _short(root),
            "changed_declarations": len(seeds),
            "dependents": len(code),
            "files": len(files),
            "by_depth": {str(k): by_depth[k] for k in sorted(by_depth)},
            "entry_points": {kind: counts[kind] for kind in KINDS if counts[kind]},
        }
        # How a failure of the change reaches each entry point, on its
        # chain: handled on the way (a try/catch or .catch around a call),
        # or not.
        caught = sum(1 for _, _, node in entries if self.caught_at(node) is not None)
        if caught:
            answer["failure"] = {
                "caught_on_chain": caught,
                "propagates": len(entries) - caught,
            }
        if group is not None:
            return json.loads(
                json.dumps(
                    {
                        **answer,
                        **self.expand(group, groups, entries, max_entries, offset),
                        "reading": _READING,
                    }
                )
            )
        # The largest group of every role first, so no role is hidden, then
        # the rest in order.
        # Then one group per component and role before a second of the same
        # role from one component, so generic groups of one service do not
        # crowd out the others.
        first = {}
        for g in groups:
            first.setdefault(g["role"], g["id"])
        picked = set(first.values())
        covered = {
            (g["role"], self.group_component(g)) for g in groups if g["id"] in picked
        }
        for g in groups:
            if len(picked) >= max_groups:
                break
            where = (g["role"], self.group_component(g))
            if where not in covered:
                covered.add(where)
                picked.add(g["id"])
        for g in groups:
            if len(picked) >= max_groups:
                break
            picked.add(g["id"])
        shown = [g for g in groups if g["id"] in picked]
        # Examples round robin, so a small max_entries still shows every
        # group listed.
        examples = [[] for _ in shown]
        budget, rank = max_entries, 0
        while budget > 0:
            added = False
            for i, g in enumerate(shown):
                if budget and rank < len(g["members"]):
                    examples[i].append(g["members"][rank])
                    budget -= 1
                    added = True
            if not added:
                break
            rank += 1
        answer["groups"] = []
        for g, chosen in zip(shown, examples):
            out = {"id": g["id"], "role": g["role"], "count": len(g["members"])}
            if g["owner"]:
                out["file"] = g["where"]
            if g.get("header"):
                out["header"] = g["header"]
            if chosen:
                out["examples"] = [
                    self.item(*e, in_file=bool(g["owner"])) for e in chosen
                ]
            answer["groups"].append(out)
        rest = [g for g in groups if g["id"] not in picked]
        if rest:
            by_role = defaultdict(int)
            for g in rest:
                by_role[g["role"]] += len(g["members"])
            answer["more_groups"] = {
                "groups": len(rest),
                "entry_points": dict(
                    sorted(by_role.items(), key=lambda kv: KINDS.index(kv[0]))
                ),
            }
        # The wrappers between the change and the entry points: the
        # functions that callers reach the resource through.
        via, unlisted = self.via(entries)
        if via:
            answer["via"] = via
            if unlisted:
                answer["more_via"] = unlisted
        # Every component, so no service the change reaches goes unseen.
        answer["by_component"] = components
        answer["completeness"] = completeness
        contracts = sorted(
            {
                f"{nodes[n].get('contract_kind') or 'Contract'} {nodes[n].get('name')}"
                for n in depth
                if depth[n] > 0 and nodes[n].get("contract")
            }
        )
        if contracts:
            answer["crosses_contracts"] = contracts[:20]
            if len(contracts) > 20:
                answer["crosses_contracts_total"] = len(contracts)
        answer["reading"] = _READING
        return json.loads(json.dumps(answer))

    def expand(self, ident, groups, entries, max_entries, offset):
        if ident.startswith("component:"):
            name = ident[len("component:") :]
            members = [e for e in entries if self.component(e[2]) == name]
            order = {kind: i for i, kind in enumerate(KINDS)}
            members.sort(
                key=lambda e: (
                    order[e[0]],
                    self.depth[e[2]],
                    self.nodes[e[2]].get("file") or "",
                    self.nodes[e[2]].get("start_line") or 0,
                )
            )
            head = {"id": ident}
        else:
            found = [g for g in groups if g["id"] == ident]
            if not found:
                raise ValueError(
                    f"no group {ident}; pass an id from groups or by_component"
                )
            (g,) = found
            members = g["members"]
            head = {"id": g["id"], "role": g["role"]}
            if g["owner"]:
                head["file"] = g["where"]
            if g.get("header"):
                head["header"] = g["header"]
        page = members[offset : offset + max_entries]
        listed = []
        for kind, label, node in page:
            item = self.item(kind, label, node, in_file="file" in head)
            if ident.startswith("component:"):
                item = {"role": kind, **item}
            listed.append(item)
        return {
            "group": {**head, "count": len(members)},
            "entries": listed,
            "remaining": max(0, len(members) - offset - len(page)),
        }


_READING = (
    "chain: entry > ... > change, shortest; 'X ...' continues as an earlier "
    "chain; [brackets] are routes, messages or tables between services. "
    "Roles: api handles a route, RPC or GraphQL field; consumer reads a "
    "queue; receives_value is downstream of a changed value (a variable, "
    "configuration key, field or column the change sets, writes or is): a "
    "declaration its readers pass what they derive from it to, or the "
    "handler of a request carrying it, '(receives value from)' on the chain; "
    "run is a job or callback that runs inside the change (an "
    "implementation of an interface method a caller calls in a function it "
    "passes to the change, such as a job inside a lock); interface is an interface method nothing calls, run through it; "
    "managed is an uncalled method of a class with decorators or base types "
    "(header shows them), run by a framework, container or interface caller; "
    "uncalled: nothing in the graph calls it. Pass group=<id> for all of a "
    "group's entry points. shared_resources: datastores, message "
    "destinations and configuration keys the change itself uses; "
    "getBlastRadius with one's subject reaches every place that uses it, "
    "across files and services, in one call. "
    "caught_at: a declaration on the chain calls the "
    "next one inside a try with a catch (or chains .catch), so a failure of "
    "the change is handled there and the entry point sees a fallback, not "
    "the error; failure counts the entry points each way. via: the "
    "declarations 1 to 3 code hops from the change that are not entry "
    "points (the wrappers callers reach it through), nearest first, with "
    "how many entry points reach the change through each."
)
