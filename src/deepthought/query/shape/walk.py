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


# Queries that answer each value of a list parameter on its own, from that
# node and the links touching it (one hop): ``{query: (list parameter,
# column naming the value, what the value is)}``, the value being an
# element id ("id"), a qualified name ("key") or a file path ("path").
# Their rows are kept per value while a snapshot stays complete, and a
# checkout takes the rows of what its layer leaves alone from the
# snapshot (``overlay_reader``).
PER_NODE = {}


def per_node(query, parameter, column, by="id"):
    """Register ``query`` as answering each value of ``parameter`` on its
    own (``PER_NODE``); returns it."""
    PER_NODE[query] = (parameter, column, by)
    return query


class Reader:
    """Runs one read query at a time on a snapshot or a checkout."""

    def __init__(self, tx, params, snapshot=None):
        self.tx = tx
        self.params = params
        # (repo, snapshot id) when it reads a stored snapshot as it is, not
        # a checkout over it: what it reads is then the snapshot's alone.
        self.snapshot = snapshot
        self._kept = None

    async def __call__(self, query, **parameters):
        known = PER_NODE.get(query)
        if (
            known is not None
            and self.snapshot is not None
            and isinstance(parameters.get(known[0]), list)
        ):
            return await self._per_node(query, parameters, *known[:2])
        return await self._run(query, parameters)

    async def _run(self, query, parameters):
        result = await self.tx.run(
            checkout_cypher.rewrite(query), {**self.params, **parameters}
        )
        return [record.data() async for record in result]

    async def _per_node(self, query, parameters, name, column):
        """Rows of a ``PER_NODE`` query, each value's read once per
        snapshot. Callers get their own copies of the rows: a flow walk
        marks the rows it reads."""
        if self._kept is None:
            from ..blast_radius import snapshot_cached

            self._kept = await snapshot_cached(
                self.tx, *self.snapshot, "flow rows", _new_kept
            )
        others = repr(sorted((k, repr(v)) for k, v in parameters.items() if k != name))
        values = parameters[name]
        ask = list(
            dict.fromkeys(v for v in values if (query, others, v) not in self._kept)
        )
        if ask:
            found = {v: [] for v in ask}
            for row in await self._run(query, {**parameters, name: ask}):
                found.setdefault(row[column], []).append(row)
            for value, rows in found.items():
                self._kept[(query, others, value)] = rows
        return [
            dict(row)
            for value in dict.fromkeys(values)
            for row in self._kept.get((query, others, value), ())
        ]


async def _new_kept():
    return {}


def snapshot_reader(tx, repo_url, snapshot_id):
    """A ``Reader`` over one stored snapshot."""
    return Reader(
        tx,
        checkout_cypher.checkout_params(repo_url, snapshot_id, [], []),
        (repo_url, snapshot_id),
    )


# What a layer changes, read without the checkout rule: the snapshot's
# nodes whose keys it touches and the layer's own nodes, each with the
# nodes it links to either way.
_TOUCHED_NEAR = (
    "MATCH (t) WHERE t.repo_url = $__dt_repo AND t.snapshot_id = $__dt_base "
    "AND t.qualified_name IN $__dt_touched "
    "OPTIONAL MATCH (t)--(n) "
    "RETURN elementId(t) AS id, labels(t) AS labels, "
    "collect(DISTINCT elementId(n)) AS near"
)
_LAYER_NEAR = (
    "MATCH (v) WHERE elementId(v) IN $__dt_visible "
    "OPTIONAL MATCH (v)--(n) "
    "RETURN elementId(v) AS id, labels(v) AS labels, "
    "collect(DISTINCT elementId(n)) AS near"
)
# Nodes whose change moves files between packages: the bounds a walk keeps
# (``processes``).
_STRUCTURE = {"File", "Component"}


class OverlayReader(Reader):
    """A checkout read where the ``PER_NODE`` queries ask the checkout only
    about what its layer can change and take the rest from the snapshot
    under it (``base``, a ``snapshot_reader``).

    A layer copies every link of a node it changes into its copy, so a
    snapshot node keeps exactly its snapshot links in the checkout unless
    it is touched or links to a touched node or a layer node (``changed``):
    a one-hop answer about any other node is the snapshot's. Keys the layer
    touches (``touched``) are asked of the checkout, and file paths are
    whenever the layer changes a file or package node (``structure``)."""

    def __init__(self, tx, params, base, changed, touched, structure):
        super().__init__(tx, params)
        self.base = base
        self.changed = changed
        self.touched = touched
        self.structure = structure

    def _from_base(self, by, value):
        if by == "id":
            return value not in self.changed
        if by == "key":
            return value not in self.touched
        return not self.structure

    async def __call__(self, query, **parameters):
        known = PER_NODE.get(query)
        if known is None or not isinstance(parameters.get(known[0]), list):
            return await self._run(query, parameters)
        name, _, by = known
        same, own = [], []
        for value in parameters[name]:
            (same if self._from_base(by, value) else own).append(value)
        rows = await self.base(query, **{**parameters, name: same}) if same else []
        if own:
            rows += await self._run(query, {**parameters, name: own})
        return rows


async def overlay_reader(tx, params, base):
    """An ``OverlayReader`` of the checkout ``params`` names
    (``checkout_cypher.checkout_params``) over ``base``, the snapshot it
    sits on."""
    changed, structure = set(), False
    for query in (_TOUCHED_NEAR, _LAYER_NEAR):
        result = await tx.run(query, params)
        async for record in result:
            changed.add(record["id"])
            changed.update(record["near"])
            structure = structure or bool(_STRUCTURE & set(record["labels"]))
    return OverlayReader(
        tx, params, base, changed, set(params["__dt_touched"]), structure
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


per_node(_HOPS, "ids", "src")
per_node(_FILE_COMPONENTS, "files", "path", "path")
