"""Whether a change step changes the shape of the code it changes.

A step says what a declaration's header becomes (``signature``, or
``signatures`` per part); the engine compares it with the header the graph
holds and decides the step's kind. The agent never labels a change as a
signature or behaviour change itself:

- the same parameters and result: the shape stays (a behaviour change);
- parameters added after the existing ones that callers may leave out (a
  default value, an optional parameter, a rest or variadic parameter), a
  parameter renamed where callers pass parameters by position (every focus
  language but Python), or a result written down that was left to
  inference (not Go, which writes every result): the shape stays for every
  caller;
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


# Words that may follow a declaration's name before its parameters:
# ``const f = async (...) =>``, ``const f = function (...)``.
_AFTER_NAME = {"async", "function"}


def _name(prefix):
    found = re.findall(r"[A-Za-z_$][\w$]*", prefix)
    if "=" in prefix:
        while found and found[-1] in _AFTER_NAME:
            found.pop()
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


def _positional(prefix):
    """Whether callers pass this header's parameters by position only: every
    focus language but Python, whose callers may name them (``def``)."""
    return re.search(r"(^|\s)def\s", " " + prefix) is None


def _go(prefix):
    return re.match(r"\s*func\b", prefix) is not None


def _param_types(params, go):
    """Each parameter as (type, optional), its name left out: the text after
    ``:`` (TypeScript, Python), else after the name (Go, where names sharing
    one type take the type of the next that has one); a JavaScript parameter
    has no type."""
    out = []
    for p in params:
        p = _without_default(p).rstrip("=").strip() if not go else p
        if go:
            words = p.split(None, 1)
            kind = words[1].strip() if len(words) == 2 else None
        else:
            kind = p.split(":", 1)[1].strip() if ":" in p else ""
        out.append([kind, _optional(p) or re.match(r"^[\w$]+\?", p) is not None])
    if go:
        for i in range(len(out) - 2, -1, -1):
            if out[i][0] is None:
                out[i][0] = out[i + 1][0]
    return [tuple(x) for x in out]


# Go words that begin a type, not a name.
_GO_TYPE_WORDS = {"chan", "func", "map", "struct", "interface"}


def _go_any(text):
    return re.sub(r"\binterface\{\}", "any", text)


def _go_result(result):
    """A Go result as the types callers receive: names left out (a result
    list is all named or all unnamed), ``interface{}`` read as ``any``."""
    result = _go_any(result)
    if not (result.startswith("(") and result.endswith(")")):
        return result
    entries = _split_top(result[1:-1])
    words = [e.split(None, 1) for e in entries]
    named = any(
        len(w) == 2
        and re.fullmatch(r"[A-Za-z_]\w*", w[0])
        and w[0] not in _GO_TYPE_WORDS
        for w in words
    )
    if named:
        types = [kind for kind, _ in _param_types(entries, True)]
    else:
        types = entries
    return ",".join(_norm(t or "") for t in types)


def _takes_more(pa, pb, prefix, go):
    """Whether each parameter of ``pb`` takes what the one at its place in
    ``pa`` took, and some take more: same names and count, each type the
    same or a union (``A | B``, ``Union[A, B]``, ``Optional[A]``) holding
    every alternative the old type had. Callers passing what they pass
    today still fit."""
    if go or len(pa) != len(pb):
        return False
    old_names = [p.split(":", 1)[0].strip() for p in pa]
    new_names = [p.split(":", 1)[0].strip() for p in pb]
    if old_names != new_names:
        return False
    old_types = _param_types(pa, go)
    new_types = _param_types(pb, go)
    wider = False
    for (old, _), (new, _) in zip(old_types, new_types):
        if old == new:
            continue
        if not old or not new:
            return False
        before, after = _alternatives(old), _alternatives(new)
        if not before <= after:
            return False
        wider = True
    return wider


def _alternatives(written):
    """The alternatives a written type allows: its top-level ``|`` parts,
    or the arguments of ``Union[...]`` / ``Optional[...]``."""
    text = written.strip()
    found = re.fullmatch(r"(?:typing\.)?(Union|Optional)\[(.*)\]", text)
    if found:
        parts = set(_norm(x) for x in _split_top(found.group(2)))
        if found.group(1) == "Optional":
            parts.add("None")
        return parts
    return {_norm(x) for x in _split_top(text, "|")}


def _without_default(param):
    """A parameter with its default value left out (the default kept as a
    mark): callers that leave it out still may."""
    match = re.search(r"(?<![=!<>])=(?![=>])", param)
    return param[: match.end()] if match else param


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
    go = _go(a[0])
    if go:
        # Go: ``any`` is ``interface{}``, and a result's names do not
        # change what callers receive.
        pa, pb = [_go_any(p) for p in pa], [_go_any(p) for p in pb]
        ra, rb = _go_result(ra), _go_result(rb)
    if pa == pb and ra == rb:
        return "same", "same parameters and result"
    params_same = pa == pb or (
        len(pa) == len(pb)
        and _positional(a[0])
        and _param_types(pa, go) == _param_types(pb, go)
    )
    if ra != rb and not go and ra and rb.startswith((ra + "[", ra + "<")):
        # A bare generic result given its type arguments (``Callable`` ->
        # ``Callable[[Conn], Repo]``): the same value, written precisely.
        return "compatible", "the result's type is written more precisely"
    if ra != rb and not (not ra and not go):
        return "changed", f"result {ra or '(none)'} -> {rb or '(none)'}"
    # An unwritten result (TypeScript, JavaScript, Python) is the one the
    # code returns: writing it down changes nothing for callers. Go writes
    # every result, so a Go header without one returns nothing.
    if params_same:
        return "compatible", (
            "the result is written down"
            if ra != rb
            else "only parameter names changed; callers pass them by position"
        )
    if [_without_default(p) for p in pa] == [_without_default(p) for p in pb]:
        return "compatible", "only default values changed"
    if pb[: len(pa)] == pa and all(_optional(p) for p in pb[len(pa) :]):
        return "compatible", "only parameters callers may leave out were added"
    if _takes_more(pa, pb, a[0], go):
        return "compatible", "parameter types only take more (each takes what it took)"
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
    "WITH d, collect(DISTINCT u) + collect(DISTINCT v) AS us "
    "OPTIONAL MATCH (own:Symbol)-[:CONTAINS]->(d) WHERE own.kind IN $type_kinds "
    "RETURN d.name AS name, d.qualified_name AS qualified_name, "
    "d.signature AS signature, d.kind AS kind, d.file_path AS file, "
    "own.qualified_name AS owner, size(us) AS users, "
    "size(reduce(fs = [], f IN [x IN us | coalesce(x.file_path, x.path)] | "
    "CASE WHEN f IN fs THEN fs ELSE fs + f END)) AS user_files "
    "ORDER BY name"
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
    "WITH d, collect(x.name) AS all "
    "RETURN d.name AS name, d.qualified_name AS qualified_name, "
    "all[0..25] AS members, all AS all_members ORDER BY name"
)


# Words that may stand before a member's name in a type's header without
# being the name: TypeScript/JavaScript modifiers, Python's ``def`` and
# ``async``, Go's ``func``.
_MODIFIERS = {
    "readonly",
    "public",
    "private",
    "protected",
    "static",
    "declare",
    "abstract",
    "override",
    "async",
    "def",
    "get",
    "set",
    "func",
}
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def _body(header):
    """The member list of a type's header: the outermost lines of a Python
    class's body (docstrings left out), else what its outermost braces hold
    (a TypeScript/JavaScript type literal, interface or class, a Go struct
    or interface)."""
    lines = header.splitlines()
    first = lines[0].rstrip() if lines else ""
    if first.endswith(":") and "{" not in first:
        # A Python class: the members are its body's outermost lines.
        body = [x for x in lines[1:] if x.strip()]
        if not body:
            return None
        indent = min(len(x) - len(x.lstrip()) for x in body)
        return "\n".join(
            x
            for x in body
            if len(x) - len(x.lstrip()) == indent and x.strip()[0] not in "'\""
        )
    start = header.find("{")
    if start >= 0:
        depth = 0
        for i in range(start, len(header)):
            if header[i] in _OPEN:
                depth += 1
            elif header[i] in _CLOSE and not (
                # The ``>`` of an arrow (``=>``, ``->``) closes nothing.
                header[i] == ">" and header[i - 1] in "=-"
            ):
                depth -= 1
                if depth == 0:
                    return header[start + 1 : i]
        return None
    return None


def _entries(body):
    """``body`` split into its members: at ``;``, ``,`` and line ends outside
    brackets, strings and comments (the ``>`` of an arrow, ``=>`` or ``->``,
    closes nothing). Each member comes with whether a comma ended it."""
    out, depth, cur, quote, i = [], 0, [], None, 0
    while i < len(body):
        ch = body[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(body):
                cur.append(body[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
            cur.append(ch)
        elif body.startswith("/*", i):
            end = body.find("*/", i + 2)
            i = len(body) if end < 0 else end + 2
            continue
        elif body.startswith("//", i) or (ch == "#" and depth == 0):
            while i < len(body) and body[i] != "\n":
                i += 1
            continue
        elif ch in _OPEN:
            depth += 1
            cur.append(ch)
        elif ch in _CLOSE and not (ch == ">" and i and body[i - 1] in "=-"):
            depth -= 1
            cur.append(ch)
        elif ch in ";,\n" and depth <= 0:
            out.append(("".join(cur), ch == ","))
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append(("".join(cur), False))
    return [(e.strip(), comma) for e, comma in out if e.strip()]


def _unquote(name):
    return name.strip("'\"`")


def header_members(header):
    """The member names a type's header lists, in order, or None when it
    lists none it can read. An entry's name is its first identifier (or
    quoted or numeric key) after any modifier; spreads, index signatures,
    comments and decorators name no member."""
    body = _body(header or "")
    if body is None:
        return None
    names = []
    for part, comma in _entries(body):
        if part[0] in "[.@/*}…|&" or part.startswith("..."):
            continue
        if not comma and re.fullmatch(r"\*?[\w$]+", part):
            # A bare type name: a Go struct or interface embedding it (a
            # bare name before a comma is one of several sharing a type).
            continue
        if part[0] in "'\"`":
            end = part.find(part[0], 1)
            name = part[1:end] if end > 0 else None
        elif part[0].isdigit():
            name = re.match(r"[\w.]+", part).group(0)
        elif re.match(r"[\w$]+\.", part):
            # A Go struct embedding a type from another package.
            continue
        else:
            words = _IDENT.findall(part.split(":", 1)[0].split("(", 1)[0])
            while len(words) > 1 and words[0] in _MODIFIERS:
                words = words[1:]
            name = words[0] if words else None
        if name and name not in names:
            names.append(name)
    return names or None


def added_members(header, members):
    """The names a type's new header lists that the type does not hold
    today (``members``: the graph's member names): members the step adds."""
    listed = header_members(header)
    if not listed or not members:
        return []
    held = {_unquote(part_name(m)) for m in members}
    return [n for n in listed if _unquote(n) not in held]


def choice_for(step, decl):
    """How the step keeps or breaks ``decl``'s users when its shape changes
    (``callers``: one choice, or {name: choice} per part)."""
    choice = step.get("callers")
    if isinstance(choice, dict):
        name = decl["name"]
        for key, value in choice.items():
            if key == name or name.endswith("." + key):
                return value
        return None
    return choice


CHOICES = ("change", "optional", "default", "beside")


def break_ask(decl, why):
    """What a step changing ``decl``'s shape is asked before its users are
    made to change: how many break, and the narrower ways to make it."""
    return (
        f"{decl['name']}: shape changes ({why}), so {decl['users']} user(s) in "
        f"{decl['user_files']} file(s) must change. Choose callers: change (all "
        "of them change; give reason when they span more than one file), "
        "optional or default (give a header whose new parameters callers may "
        "leave out: a default value, an optional or a variadic parameter; "
        "none of them change), or beside (keep it as it is and add the new "
        "header under a new name; users move to it only where they need the "
        "new behaviour)"
    )


# What a changed declaration needs to reach the code its new behaviour uses
# (``uses``). Code a type holds (a member, or the type itself) needs an
# instance of that type or of a type inheriting from it. A declaration
# reaches one through its shape when its owner is that type, its signature
# takes or returns one, or its owner or one of its signature's types holds a
# field of that type; it reaches one already when it uses another member of
# that type today. Code no type holds (a module's or package's own functions
# and values) is reachable from anywhere. Whether a declaration that does
# not reach the type must change its shape to get one is read from how the
# code gets that type today: when most declarations using its members hold
# it on their owner (a field of their owner, set by the owner's
# constructor or when the owner is built, as a service or a store is), a
# new user is handed it too; when most get it otherwise (passed along as a
# value, built, or asked of another object), a new user can do the same. Read from the graph's CONTAINS,
# SIGNATURE_USES, USES_TYPE, INHERITS_FROM and call/read links, the same in
# every focus language.
_REACHES = (
    "EXISTS {{ MATCH (h:Symbol)-[:INHERITS_FROM*0..3]->({t}) "
    "WHERE (h)-[:CONTAINS]->({d}) OR ({d})-[:SIGNATURE_USES]->(h) "
    "OR EXISTS {{ MATCH ({d})<-[:CONTAINS]-(:Symbol)-[:CONTAINS]->(:Symbol {{kind: 'Field'}})"
    "-[:USES_TYPE]->(h) }} "
    "OR EXISTS {{ MATCH ({d})-[:SIGNATURE_USES]->(:Symbol)-[:CONTAINS]->(:Symbol {{kind: 'Field'}})"
    "-[:USES_TYPE]->(h) }} }}"
)
_HELD = (
    "EXISTS {{ MATCH (h:Symbol)-[:INHERITS_FROM*0..3]->({t}) "
    "WHERE EXISTS {{ MATCH ({d})<-[:CONTAINS]-(:Symbol)-[:CONTAINS]->(:Symbol {{kind: 'Field'}})"
    "-[:USES_TYPE]->(h) }} }}"
)
NEEDS = (
    "UNWIND $decls AS dq "
    "MATCH (d:Symbol {qualified_name: dq}) "
    "WHERE d.repo_url = $repo_url AND d.snapshot_id = $snapshot_id "
    "UNWIND $used AS uq "
    "MATCH (x:Symbol {qualified_name: uq}) "
    "WHERE x.repo_url = $repo_url AND x.snapshot_id = $snapshot_id "
    "OPTIONAL MATCH (o:Symbol)-[:CONTAINS]->(x) WHERE o.kind IN $type_kinds "
    "WITH d, x, CASE WHEN x.kind IN $type_kinds THEN x ELSE o END AS t "
    "WHERE t IS NOT NULL AND NOT last(split(x.name, '.')) IN $constructors "
    "AND NOT " + _REACHES.format(t="t", d="d") + " "
    "AND NOT EXISTS { MATCH (h:Symbol)-[:INHERITS_FROM*0..3]->(t) "
    "MATCH (d)-[:CALLS|READS_FIELD|WRITES_FIELD|REFERENCES_FUNCTION]->(m:Symbol)"
    "<-[:CONTAINS]-(h) WHERE NOT last(split(m.name, '.')) IN $constructors } "
    # How the code gets this type today: its other users, and how many of
    # them reach it through their shape.
    "CALL (t, d) { "
    "  OPTIONAL MATCH (t)-[:CONTAINS]->(m:Symbol)<-[:CALLS|READS_FIELD|WRITES_FIELD]-(u:Symbol) "
    "  WHERE u.kind IN $kinds AND u <> d AND NOT last(split(m.name, '.')) IN $constructors "
    "  AND NOT (t)-[:CONTAINS]->(u) "
    "  WITH DISTINCT u WHERE u IS NOT NULL "
    "  RETURN count(u) AS users, "
    "  count(CASE WHEN " + _HELD.format(t="t", d="u") + " THEN 1 END) AS handed "
    "} "
    "WITH d, x, t, users, handed WHERE handed * 2 > users "
    "OPTIONAL MATCH (own:Symbol)-[:CONTAINS]->(d) WHERE own.kind IN $type_kinds "
    "OPTIONAL MATCH (own)-[:CONTAINS]->(k:Symbol) "
    "WHERE last(split(k.name, '.')) IN $constructors "
    "RETURN d.name AS decl, d.qualified_name AS qualified_name, "
    "collect(DISTINCT x.name) AS uses, collect(DISTINCT t.name) AS needs, "
    "own.qualified_name AS owner, head(collect(DISTINCT k.name)) AS constructor"
)
