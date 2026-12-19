"""The walk every flow is read with: from a start, down the calls it makes.

A start (a handler, a consumer, code nothing calls) runs what CALLS and
DISPATCHES_TO reach from it, test code left out, within three bounds that
come from compiler and build facts, never from names:

- Its process. A file belongs to the innermost package a build manifest
  declares around it (a Go module, a Python project, a Node package;
  never a deployment unit such as a Compose service). Code
  of the start's component, of a component it requires (transitively), or
  of one that requires it (a library the start's component is used by)
  runs in the start's process; a call or interface dispatch into any other
  component is a compile-time possibility the process never takes, and is
  counted instead of followed. A file no manifest declares bounds nothing.
- Resolved call sites. Where a value-flow analysis resolved a call site
  (``CALLS.dispatch``: the implementations a value reaching that site can
  hold), the same site's other links (to the interface method, and from it
  every implementation by type) are dropped.
- Instantiations. Through generic code the walk keeps the type arguments
  it entered with (``CALLS.instances``), so a generic decorator reached for
  one command type calls on only that type's handler.

Queries are plain snapshot reads run through ``checkout_cypher.rewrite``,
so a plan layer's checkout is read the same way.
"""

from __future__ import annotations

from collections import defaultdict

from ...analysis.tools.components.manifests import PACKAGE_KINDS
from ...core.source_roles import source_roles
from .. import checkout_cypher

_HOPS = (
    "MATCH (a)-[r:CALLS|DISPATCHES_TO]->(b:Symbol) WHERE elementId(a) IN $ids "
    "RETURN elementId(a) AS src, elementId(b) AS id, b.name AS name, "
    "b.file_path AS file, b.start_line AS line, r.line AS at, "
    "r.call_id AS call_id, r.dispatch AS dispatch, r.instances AS instances"
)

# A process is bounded by the packages build manifests declare (a Go
# module, a Python project, a Node package), never by deployment units: a
# Compose service's dependency on another service is a network hop, not
# code linked into its process.
_FILE_COMPONENTS = (
    "MATCH (f:File)-[:PART_OF]->(c:Component) "
    "WHERE f.path IN $files AND c.kind IN $kinds "
    "WITH f.path AS path, c "
    "ORDER BY size(coalesce(c.root, '')) DESC, c.qualified_name "
    "RETURN path, collect(c.qualified_name)[0] AS component"
)

_REQUIRES = (
    "MATCH (c:Component) WHERE c.kind IN $kinds "
    "OPTIONAL MATCH (c)-[:REQUIRES*1..12]->(d:Component) WHERE d.kind IN $kinds "
    "RETURN c.qualified_name AS name, collect(DISTINCT d.qualified_name) AS required"
)


def is_test(path):
    return bool(path) and "test" in source_roles(path)


class Reader:
    """Runs one read query at a time on a snapshot or a checkout."""

    def __init__(self, tx, params, snapshot=None):
        self.tx = tx
        self.params = params
        # (repo, snapshot id) when it reads a stored snapshot as it is, not
        # a checkout over it: what it reads is then the snapshot's alone.
        self.snapshot = snapshot

    async def __call__(self, query, **parameters):
        result = await self.tx.run(
            checkout_cypher.rewrite(query), {**self.params, **parameters}
        )
        return [record.data() async for record in result]


def snapshot_reader(tx, repo_url, snapshot_id):
    """A ``Reader`` over one stored snapshot."""
    return Reader(
        tx,
        checkout_cypher.checkout_params(repo_url, snapshot_id, [], []),
        (repo_url, snapshot_id),
    )


async def hops(read, starts, max_depth):
    """({node: [(callee, instance pairs, line)]}, {node: (name, file,
    line)}) for everything within ``max_depth`` calls or dispatches of
    ``starts``, test code left out, resolved call sites' other links
    dropped (see the module)."""
    callees = {}
    info = {}
    frontier = set(starts)
    for _ in range(max_depth):
        ask = sorted(n for n in frontier if n not in callees)
        if not ask:
            break
        rows = defaultdict(list)
        for chunk in range(0, len(ask), 500):
            for row in await read(_HOPS, ids=ask[chunk : chunk + 500]):
                if not is_test(row["file"]):
                    rows[row["src"]].append(row)
        found = set()
        for n in ask:
            resolved = {r["call_id"] for r in rows[n] if r["dispatch"] and r["call_id"]}
            callees[n] = [
                (r["id"], tuple(r["instances"] or ()), r["at"])
                for r in rows[n]
                if r["dispatch"] or r["call_id"] is None or r["call_id"] not in resolved
            ]
            for r in rows[n]:
                info[r["id"]] = (r["name"], r["file"], r["line"])
            found.update(c for c, _, _ in callees[n])
        frontier = found
    return callees, info


def instances(pairs, context):
    """The instantiations a hop leads to from ``context`` (the type
    arguments the caller runs with; None when unknown), or None when the
    hop does not happen in that instantiation.

    ``pairs`` are the hop's "caller|callee" type arguments (none for a hop
    between code that is not generic). A hop into code whose instantiation
    is not known continues with an unknown one."""
    if not pairs:
        return {None}
    out = set()
    for pair in pairs:
        caller, _, callee = pair.partition("|")
        if context is None or not caller or caller == context:
            out.add(callee or None)
    return out or None


class Processes:
    """Which code can run in one process, from the build manifests (see the
    module): ``component_of`` {file: component}, ``allowed`` {component:
    itself and what it requires}."""

    def __init__(self, component_of, allowed):
        self.component_of = component_of
        self.allowed = allowed

    def runs_in(self, home, file):
        if home is None or self.allowed.get(home) is None:
            return True
        component = self.component_of.get(file)
        if component is None or component in self.allowed[home]:
            return True
        return home in (self.allowed.get(component) or ())

    def serves(self, home, file, clients):
        """Whether a type declared in ``file`` that a contract carries is
        the type the handler in ``home`` answers with: the handler's own
        process's, or a shared schema's (a .proto, an OpenAPI document),
        but not a copy in the code of a client of the contract (a
        generated SDK's), ``clients`` being the files that request or
        publish it."""
        if not file or self.runs_in(home, file):
            return True
        component = self.component_of.get(file)
        return component is None or all(
            self.component_of.get(c) != component
            for c in clients
            if not self.runs_in(home, c)
        )


async def processes(read, files):
    """``Processes`` for ``files``."""
    component_of = {}
    kinds = sorted(PACKAGE_KINDS)
    files = sorted(f for f in files if f)
    for chunk in range(0, len(files), 500):
        for row in await read(
            _FILE_COMPONENTS, files=files[chunk : chunk + 500], kinds=kinds
        ):
            component_of[row["path"]] = row["component"]
    allowed = {
        row["name"]: {row["name"], *row["required"]}
        for row in await read(_REQUIRES, kinds=kinds)
    }
    return Processes(component_of, allowed)


def reach(starts, callees, info, bounds, max_depth, max_nodes):
    """({start: {node: order}}, truncated, left) over ``callees``.

    A node's order is the call lines on the first path that reaches it,
    breadth first (the start's is ``[]``), so sorting by it follows the
    code the way it runs. The walk stays inside the process of the start's
    component and, through generic code, inside the instantiation it
    entered with. ``truncated`` names the starts whose walk hit
    ``max_nodes``; ``left`` counts, per start, the hops not followed
    because they leave its process."""
    out, truncated, left = {}, set(), {}
    for start in starts:
        home = bounds.component_of.get((info.get(start) or (None, None))[1])
        order = {start: []}
        seen = {(start, None)}
        crossed = set()
        level = [(start, None)]
        while level:
            nxt = []
            for node, context in level:
                if len(order[node]) >= max_depth:
                    continue
                for callee, pairs, line in sorted(
                    callees.get(node, ()), key=lambda c: (c[2] or 0, c[0], c[1])
                ):
                    contexts = instances(pairs, context)
                    if contexts is None:
                        continue
                    if not bounds.runs_in(home, info.get(callee, (None, None))[1]):
                        crossed.add(callee)
                        continue
                    for inner in sorted(contexts, key=str):
                        if (callee, inner) in seen:
                            continue
                        seen.add((callee, inner))
                        order.setdefault(callee, [*order[node], line or 0])
                        nxt.append((callee, inner))
            if len(order) >= max_nodes:
                truncated.add(start)
                break
            level = nxt
        out[start] = order
        left[start] = len(crossed - set(order))
    return out, truncated, left
