"""Whether a change step changes the shape of the code it changes.

A step says what a declaration's header becomes (``signature``, or
``signatures`` per part); the engine compares it with the header the graph
holds and decides the step's kind. The agent never labels a change as a
signature or behaviour change itself:

- the same parameters and result: the shape stays (a behaviour change);
- parameters added after the existing ones that callers may leave out (a
  default value, an optional parameter, a rest or variadic parameter): the
  shape stays for every caller;
- otherwise (a parameter added, removed, retyped or reordered, or the result
  changed): the shape changes, and every place that uses the declaration
  through its signature must change with it.

The comparison reads only brackets, commas and the documented markers of
an optional parameter in each focus language (Python and TypeScript/
JavaScript ``=`` defaults, TypeScript ``?``, Python ``*``/``**``, the
JavaScript/TypeScript rest and Go variadic ``...``). It never reads names.
"""

import re

_OPEN = "([{<"
_CLOSE = ")]}>"


def _split_top(text, sep=","):
    """``text`` split at ``sep`` outside brackets."""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _norm(text):
    text = re.sub(r"\s+", " ", text or "").strip()
    return re.sub(r"\s*([(),:=?*<>\[\]{}|&])\s*", r"\1", text)


def _header(signature):
    """(text before the parameters, parameter list, result) of a header, or
    None when it has no parameter list. The parameter list is the first
    top-level bracket pair after the name (a Go method's receiver comes
    first and is skipped when another list follows it)."""
    text = (signature or "").strip().rstrip("{").rstrip(":").strip()
    lists, depth, start = [], 0, None
    for i, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0:
                lists.append((start, i))
        elif depth == 0 and lists and text[i : i + 2] == "=>":
            break
    if not lists:
        return None
    start, end = lists[0]
    # Go: func (r T) Name(params) result: the first list is the receiver.
    if len(lists) > 1 and re.fullmatch(r"\s*func\s*", text[:start]):
        start, end = lists[1]
    return text[:start], text[start + 1 : end], text[end + 1 :]


def _name(prefix):
    found = re.findall(r"[A-Za-z_$][\w$]*", prefix)
    return found[-1] if found else ""


def _optional(param):
    """A parameter callers may leave out: a default value (Python, JS/TS),
    an optional parameter (TS ``name?``), varargs (Python ``*``/``**``) or a
    rest/variadic parameter (JS/TS ``...name``, Go ``name ...T``)."""
    p = param.strip()
    return (
        p.startswith(("*", "..."))
        or " ..." in p
        or "=" in p
        or re.match(r"^[\w$]+\?", p) is not None
    )


def compare(old, new):
    """``("same" | "compatible" | "changed" | "renamed" | "unknown", why)``:
    how the header ``new`` differs from ``old`` for the code that uses it."""
    a, b = _header(old), _header(new)
    if a is None or b is None:
        return "unknown", "no parameter list to compare"
    old_name, new_name = _name(a[0]), _name(b[0])
    if old_name and new_name and old_name != new_name:
        return "renamed", f"{old_name} -> {new_name}"
    pa = [_norm(p) for p in _split_top(a[1])]
    pb = [_norm(p) for p in _split_top(b[1])]
    ra, rb = _norm(a[2]), _norm(b[2])
    if pa == pb and ra == rb:
        return "same", "same parameters and result"
    if ra != rb:
        return "changed", f"result {ra or '(none)'} -> {rb or '(none)'}"
    if pb[: len(pa)] == pa and all(_optional(p) for p in pb[len(pa) :]):
        return "compatible", "only parameters callers may leave out were added"
    return "changed", f"parameters ({', '.join(pa)}) -> ({', '.join(pb)})"


# Declarations a step's target holds whose header the step may change: the
# target itself, else its named parts (a file's declarations, a class's or
# struct's members), each with the places linked to it by a compiler or
# indexer through its signature.
_KINDS = ["Function", "Method"]
_USERS = "CALLS|REFERENCES_FUNCTION"
SHAPE_DECLS = (
    "MATCH (r:GraphNode) WHERE (r.qualified_name = $root OR (r:File AND r.path = $root)) "
    "AND r.repo_url = $repo_url AND r.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (r)-[:CONTAINS|DEFINES]->(m:Symbol) "
    "WHERE $parts <> [] AND m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    # A part names a declaration by its name or by a dotted suffix of it
    # (``Impl.Put`` is that type's method, ``Put`` every Put the target
    # holds).
    "AND any(p IN $parts WHERE m.name = p OR m.name ENDS WITH '.' + p) "
    "WITH r, collect(DISTINCT m) AS members "
    "UNWIND (CASE WHEN $parts = [] THEN [r] ELSE members END) AS d "
    "WITH DISTINCT d WHERE d.kind IN $kinds AND d.signature IS NOT NULL "
    "OPTIONAL MATCH (u)-[e:" + _USERS + "]->(d) "
    "WHERE e.evidence_type = 'resolved' AND u.repo_url = $repo_url "
    "AND u.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (k:Class)-[:CONTAINS]->(d) "
    "WHERE last(split(d.name, '.')) IN $constructors "
    "OPTIONAL MATCH (v)-[f:CALLS]->(k) WHERE f.evidence_type = 'resolved' "
    "RETURN d.name AS name, d.signature AS signature, "
    "count(DISTINCT u) + count(DISTINCT v) AS users ORDER BY name"
)


def part_name(name):
    return (name or "").rsplit(".", 1)[-1]


def given_for(step, decl):
    """The new header the step gives for ``decl``: ``signatures`` keyed by
    the part's or declaration's name, else ``signature`` for a step on one
    declaration."""
    sigs = step.get("signatures") or {}
    name = decl["name"]
    for key, header in sigs.items():
        if key == name or name.endswith("." + key):
            return header
    return step.get("signature")


# A type's shape is its members: a signature change names the members whose
# shape changes, so only the code using those members must change with it.
# The declarations a step's target or parts name whole that are types with
# members, each with up to 25 member names.
TYPE_KINDS = ["Struct", "Interface", "Class", "Type", "TypeAlias", "Enum"]
WHOLE_TYPES = (
    "MATCH (r:GraphNode) WHERE (r.qualified_name = $root OR (r:File AND r.path = $root)) "
    "AND r.repo_url = $repo_url AND r.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (r)-[:CONTAINS|DEFINES]->(m:Symbol) "
    "WHERE $parts <> [] AND m.repo_url = $repo_url AND m.snapshot_id = $snapshot_id "
    "AND any(p IN $parts WHERE m.name = p OR m.name ENDS WITH '.' + p) "
    "WITH r, collect(DISTINCT m) AS members "
    "UNWIND (CASE WHEN $parts = [] THEN [r] ELSE members END) AS d "
    "WITH DISTINCT d WHERE d.kind IN $kinds "
    "MATCH (d)-[:CONTAINS]->(x:Symbol) "
    "WITH d, x ORDER BY x.start_line "
    "RETURN d.name AS name, collect(x.name)[0..25] AS members ORDER BY name"
)
