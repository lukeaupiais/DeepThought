"""Fold one change's reach into groups a developer would name.

A blast-radius walk gives every reached place the hop it came from
(``parent[node] = (from, link, line, ...)``). This module folds those
places into groups without reading any names: each place joins the group of
its *nearest shared point* on its chain back to the change.

Shared points:

- a contract node (a route, RPC method, topic, table, column, setting): all
  places reached through contracts of one kind under one shared point form
  one group, so forty endpoints do not make forty groups;
- an interface: a declaration the walk leaves through ``DISPATCHES_TO``;
  places reached through it group by the type holding it, not by method;
- a shared step: a declaration that two or more real callers among this
  change's users go through. Only calls count as uses: a link that only
  registers a function (``REFERENCES_FUNCTION``), a test, and the contract
  nodes themselves do not. A shared step exists only relative to one
  change, which is why this is computed per change and not stored.

The group key is flat: the nearest shared point, the place's role, its
component, the kind of link into the shared point, the part of the changed
code its chain starts from (the seed it hangs off when the shared point is
the change itself), and whether it is a direct user of the shared point.
A flat key names nothing upstream of the nearest shared point, so a group
keeps its members when unrelated code higher up the chain changes.
"""

from collections import Counter, defaultdict
import hashlib
import json

from ..core.source_roles import source_roles

# A link that only registers or passes a function (a router or a handler
# table taking it as a value) is wiring, not a use of it.
WIRING_LINKS = frozenset({"REFERENCES_FUNCTION"})
# The walk leaves an interface method for its implementations this way.
DISPATCH_LINKS = frozenset({"DISPATCHES_TO"})


def _is_test(info):
    roles = source_roles(info.get("file") or "")
    return "test" in roles or "mock" in roles


def _hop(parent, node):
    hop = parent.get(node)
    return (hop[0], hop[1]) if hop else (None, None)


class _Walk:
    def __init__(self, nodes, parent, depth, seeds, entries, components):
        self.nodes, self.parent, self.depth = nodes, parent, depth
        self.seeds = set(seeds)
        self.components = components
        self.roles = {node: kind for kind, _, node in entries}
        self.reached = [n for n in nodes if n in parent and n not in self.seeds]
        self.kids = defaultdict(set)
        for node in self.reached:
            self.kids[_hop(parent, node)[0]].add(node)
        self.through = Counter()
        for node in self.reached:
            seen, current = set(), _hop(parent, node)[0]
            while current is not None and current not in seen:
                seen.add(current)
                self.through[current] += 1
                current = _hop(parent, current)[0]

    def role(self, node):
        if node in self.roles:
            return self.roles[node]
        if self.nodes[node].get("contract"):
            return "contract"
        return "test" if _is_test(self.nodes[node]) else "code"

    def users(self, node):
        """Distinct real callers of ``node`` among the reached places."""
        return {
            kid
            for kid in self.kids.get(node, ())
            if _hop(self.parent, kid)[1] not in WIRING_LINKS
            and not self.nodes[kid].get("contract")
            and self.role(kid) != "test"
        }

    def shared_kind(self, node):
        info = self.nodes[node]
        if info.get("contract"):
            return "contract"
        if node in self.seeds:
            return None
        if any(
            _hop(self.parent, kid)[1] in DISPATCH_LINKS
            for kid in self.kids.get(node, ())
        ):
            return "interface"
        if len(self.users(node)) > 1 and self.through[node] > 1:
            return "shared_step"
        return None

    def component(self, node):
        return self.components.get(self.nodes[node].get("file"), "?")


def interface_points(nodes, parent, depth, seeds, entries, components):
    """The reached declarations the fold treats as interfaces: callers look
    up the type holding each (``owners``) before calling ``fold``."""
    walk = _Walk(nodes, parent, depth, seeds, entries, components)
    return sorted(
        n for n in set(walk.reached) | walk.seeds if walk.shared_kind(n) == "interface"
    )


def fold(nodes, parent, depth, seeds, entries, components, owners=None):
    """Groups of the places a walk reached.

    ``nodes``, ``parent``, ``depth``, ``entries`` and ``components`` are the
    blast-radius walk's (see ``blast_radius._View``); ``seeds`` the changed
    declarations; ``owners`` maps interface points to the type holding them
    (``{"name", "file"}``), as ``blast_radius._owners`` reads it.

    Returns a list of groups, largest first, each with its ``key`` (a short
    hash of the flat key), the key's parts and its ``members`` (node ids).
    """
    owners = owners or {}
    walk = _Walk(nodes, parent, depth, seeds, entries, components)
    shared = {}
    for node in set(walk.reached) | walk.seeds:
        kind = walk.shared_kind(node)
        if kind:
            shared[node] = kind

    def point_id(node):
        kind = shared[node]
        info = nodes[node]
        if kind == "contract":
            return ("contract", info.get("contract_kind") or info.get("kind"))
        if kind == "interface":
            owner = owners.get(node)
            if owner:
                return ("interface", owner.get("file"), owner.get("name"))
        return (kind, info.get("file"), info.get("name"))

    groups = {}
    for node in walk.reached:
        below, current = node, _hop(parent, node)[0]
        seen = set()
        while (
            current is not None
            and current not in shared
            and current not in walk.seeds
            and current not in seen
        ):
            seen.add(current)
            below, current = current, _hop(parent, current)[0]
        link = _hop(parent, below)[1]
        if current is None or current in walk.seeds:
            seed = nodes.get(current, {}) if current is not None else {}
            point = ("change", seed.get("file"), seed.get("name"))
            point_depth = 0
        else:
            point = point_id(current)
            point_depth = depth.get(current, 0)
        direct = depth.get(node, 0) - point_depth <= 1
        parts = {
            "through": point,
            "role": walk.role(node),
            "component": walk.component(node),
            "link": link,
            "direct": direct,
        }
        key = json.dumps(parts, sort_keys=True, default=str)
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "key": hashlib.sha256(key.encode()).hexdigest()[:16],
                **parts,
                "members": [],
            }
        group["members"].append(node)
    out = list(groups.values())
    for group in out:
        group["members"].sort(
            key=lambda n: (nodes[n].get("file") or "", nodes[n].get("start_line") or 0)
        )
    out.sort(key=lambda g: (-len(g["members"]), g["key"]))
    return out


def label(group, nodes):
    """A short label put together from the group's key: how many places,
    of which role, in which component, reached how and through what."""
    count = len(group["members"])
    through = group["through"]
    if through[0] == "change":
        where = f"the change ({through[2]})" if through[2] else "the change"
    elif through[0] == "contract":
        where = f"{through[1]} contracts"
    else:
        where = f"{through[0].replace('_', ' ')} {through[2]}"
    how = "directly" if group["direct"] else "further on"
    return (
        f"{count} {group['role']} place{'s' if count != 1 else ''} in "
        f"{group['component']}, {how} through {where} ({group['link']})"
    )
