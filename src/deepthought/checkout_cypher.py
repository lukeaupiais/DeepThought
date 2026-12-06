"""Read Cypher against a layer checkout instead of one snapshot.

A checkout is a shared snapshot plus a chain of layers that hold only changed
nodes (see ``layers``). One rule says what a checkout sees: a snapshot node
whose key no layer in the chain touched, or the nearest layer's copy of a key
unless that copy is a tombstone. Links need no rule of their own: a layer
copies the links into every node it changes, so a link is seen exactly when
both of its ends are.

``rewrite`` adds that rule to every node a query matches, so a query written
for a plain snapshot reads the checkout unchanged:

- each node pattern ``(n:L {..})`` gains an inline ``WHERE``;
- a variable-length relationship ``-[r:T*1..3]->`` becomes the equivalent
  quantified group ``((a)-[r:T]->(b)){1,3}`` so the nodes along it are
  filtered too;
- ``shortestPath(..)`` / ``allShortestPaths(..)`` become ``SHORTEST 1`` /
  ``ALL SHORTEST`` over that group.

A layer stores its links as ``LAYER_<type>`` so that code reading the shared
snapshot by link type never walks into a layer. The rewriter reads both:
``[:CALLS]`` becomes ``[:CALLS|LAYER_CALLS]`` and ``type(r)`` gives back
``CALLS`` for either.

What the rewriter cannot place it refuses (``CheckoutQueryError``) rather than
run a query that could see hidden nodes.
"""

from __future__ import annotations

import re

VISIBLE = (
    "(({v}.snapshot_id = $__dt_base AND {v}.repo_url = $__dt_repo"
    " AND NOT coalesce({v}.qualified_name, '')"
    " IN $__dt_touched) OR elementId({v}) IN $__dt_visible)"
)

LINK_PREFIX = "LAYER_"
_TYPE_OF = (
    "CASE WHEN type({x}) STARTS WITH '" + LINK_PREFIX + "'"
    " THEN substring(type({x}), " + str(len(LINK_PREFIX)) + ") ELSE type({x}) END"
)

_IDENT = r"(?:[A-Za-z_][A-Za-z0-9_]*|`[^`]+`)"
_NODE = re.compile(
    r"^\s*(?P<var>" + _IDENT + r")?\s*"
    r"(?P<labels>(?::\s*[^{}()\[\]]*?)?)\s*"
    r"(?P<props>\{.*\})?\s*"
    r"(?:WHERE\s+(?P<where>.*))?\s*$",
    re.S | re.I,
)
_REL = re.compile(
    r"^\s*(?P<var>" + _IDENT + r")?\s*"
    r"(?P<types>(?::\s*[^{}*\[\]]*?)?)\s*"
    r"(?P<range>\*\s*(?P<lo>\d+)?\s*(?:(?P<dots>\.\.)\s*(?P<hi>\d+)?)?)?\s*"
    r"(?P<props>\{.*\})?\s*"
    r"(?:WHERE\s+(?P<where>.*))?\s*$",
    re.S | re.I,
)
_KEYWORDS_BEFORE_PATTERN = {"MATCH", "MERGE", "CREATE", "SHORTEST", "ANY"}
# Words after which a parenthesis starts a pattern only when an arrow follows.
_KEYWORDS_BEFORE_EXPRESSION = {
    "WHERE",
    "AND",
    "OR",
    "XOR",
    "NOT",
    "RETURN",
    "WITH",
    "EXISTS",
    "WHEN",
    "THEN",
    "ELSE",
    "IN",
    "AS",
    "DISTINCT",
}


class CheckoutQueryError(ValueError):
    """A query the checkout rewriter cannot make safe."""


def _scan(text):
    """Return (pairs, opener->closer index) for (), [], {} outside strings."""
    pairs, stack, i, n = {}, [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c == "`":
            i = text.index("`", i + 1) + 1 if "`" in text[i + 1 :] else n
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "([{":
            stack.append(i)
        elif c in ")]}":
            if not stack:
                raise CheckoutQueryError("Unbalanced brackets in the query")
            pairs[stack.pop()] = i
        i += 1
    if stack:
        raise CheckoutQueryError("Unbalanced brackets in the query")
    return pairs


def _prev(text, i):
    j = i - 1
    while j >= 0 and text[j].isspace():
        j -= 1
    return j


def _next(text, i):
    j = i + 1
    while j < len(text) and text[j].isspace():
        j += 1
    return j


def k_start(text, i):
    """Where the function name before the parenthesis at ``i`` starts."""
    j = _prev(text, i)
    while j >= 0 and (text[j].isalnum() or text[j] == "_"):
        j -= 1
    return j + 1


def _returned_bare(r, text, start, close):
    """Whether ``text[start:close+1]`` is a whole RETURN item with no alias."""
    if any(o < start and close < c for o, c in r.pairs.items()):
        return False
    before = text[:start].rstrip()
    if not (before.endswith(",") or re.search(r"\b(RETURN|DISTINCT)$", before, re.I)):
        return False
    clause = list(
        re.finditer(r"\b(RETURN|WITH|MATCH|WHERE|ORDER|UNWIND)\b", before, re.I)
    )
    if not clause or clause[-1].group(1).upper() != "RETURN":
        return False
    after = text[close + 1 :].lstrip()
    return (
        after == ""
        or after[0] == ","
        or re.match(r"(ORDER|SKIP|LIMIT|UNION)\b", after, re.I) is not None
    )


def _qualified(text, i):
    """Whether the word before ``text[i]`` is a property or namespace
    (``x.type(``), not the ``type`` function."""
    j = _prev(text, i)
    while j >= 0 and (text[j].isalnum() or text[j] == "_"):
        j -= 1
    return j >= 0 and text[j] in ".`"


def _word_before(text, j):
    k = j
    while k >= 0 and (text[k].isalnum() or text[k] == "_"):
        k -= 1
    return text[k + 1 : j + 1].upper()


class _Rewriter:
    def __init__(self, text):
        self.text = text
        self.pairs = _scan(text)
        self.count = 0

    def fresh(self):
        self.count += 1
        return f"__dt_v{self.count}"

    def node(self, inner):
        m = _NODE.match(inner)
        var = m.group("var") or self.fresh()
        labels = m.group("labels") or ""
        props = m.group("props") or ""
        where = VISIBLE.format(v=var)
        if m.group("where"):
            where = f"({m.group('where')}) AND {where}"
        return f"({var}{labels} {props} WHERE {where})".replace("  ", " ")

    def is_node(self, start, end):
        inner = self.text[start + 1 : end]
        if not _NODE.match(inner) or "|" in inner and "WHERE" not in inner.upper():
            return False
        if re.match(r"^\s*$", inner) is None and re.search(r"[<>=+]", _strip(inner)):
            # Comparisons outside a property map or WHERE: an expression.
            m = _NODE.match(inner)
            if not (m.group("props") or m.group("where")):
                return False
        before = _prev(self.text, start)
        if before >= 0 and (self.text[before].isalnum() or self.text[before] == "_"):
            # `count(n)`, `length(p)-1`: a call, unless a clause keyword.
            word = _word_before(self.text, before)
            if word in _KEYWORDS_BEFORE_PATTERN or word.isdigit():
                return True
            if word not in _KEYWORDS_BEFORE_EXPRESSION:
                return False
            after = _next(self.text, end)
            return self.text[after : after + 1] == "-" or self.text.startswith(
                "<-", after
            )
        after = _next(self.text, end)
        nxt = self.text[after : after + 2]
        if nxt.startswith("-") or nxt.startswith("<-") or nxt.startswith("("):
            return True
        if before < 0:
            return False
        c = self.text[before]
        if c in "->(,={[":
            if c == "(" and _word_before(self.text, _prev(self.text, before)) in {
                "CALL"
            }:
                return False
            if c == "{" and self.text[before + 1 : start].strip() == "":
                # `CALL (s) {` scope or a map literal: only MATCH-like bodies
                return True
            return True
        if c.isalnum() or c == "_":
            word = _word_before(self.text, before)
            if word in _KEYWORDS_BEFORE_PATTERN or word.isdigit():
                return True
            return False
        if c == "}":
            return True  # after a quantifier `{1,3}` or a QPP
        return False


def _types(types):
    """``:A|B`` -> ``:A|B|LAYER_A|LAYER_B``."""
    if not types or not types.strip():
        return types
    body = types.strip()[1:]
    if re.search(r"[!&%()]", body):
        raise CheckoutQueryError(
            "Relationship type expressions other than A|B are not supported"
        )
    names = [t.strip().lstrip(":").strip() for t in body.split("|")]
    if not all(names):
        raise CheckoutQueryError("Unreadable relationship types: " + types)
    layered = []
    for t in names:
        if t.startswith("`"):
            layered.append("`" + LINK_PREFIX + t[1:])
        else:
            layered.append(LINK_PREFIX + t)
    return ":" + "|".join(names + layered)


def _with_types(inner, m):
    return (
        inner[: m.start("types")] + _types(m.group("types")) + inner[m.end("types") :]
    )


def _strip(inner):
    """The text of a pattern body with maps and strings blanked."""
    out, depth, quote = [], 0, None
    for c in inner:
        if quote:
            if c == quote:
                quote = None
            continue
        if c in "'\"":
            quote = c
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0:
            out.append(c)
    text = "".join(out)
    return re.split(r"\bWHERE\b", text, flags=re.I)[0]


def _skip(text, i):
    c = text[i]
    if c in "'\"":
        j = i + 1
        while j < len(text) and text[j] != c:
            j += 2 if text[j] == "\\" else 1
        return j + 1
    if c == "`":
        j = text.find("`", i + 1)
        return len(text) if j < 0 else j + 1
    if text.startswith("//", i):
        j = text.find("\n", i)
        return len(text) if j < 0 else j
    j = text.find("*/", i + 2)
    return len(text) if j < 0 else j + 2


def rewrite(query: str) -> str:
    """Return ``query`` with the checkout rule on every node it matches."""
    r = _Rewriter(query)
    text = r.text

    def run(start=0, end=None):
        end = len(text) if end is None else end
        out, i = [], start
        while i < end:
            c = text[i]
            if c in "'\"`" or text.startswith("//", i) or text.startswith("/*", i):
                j = _skip(text, i)
                out.append(text[i:j])
                i = j
                continue
            if c == "(" and i in r.pairs:
                close = r.pairs[i]
                word = _word_before(text, _prev(text, i))
                if word == "TYPE" and not _qualified(text, i):
                    joined = "".join(out)
                    k = joined.upper().rfind("TYPE")
                    out = [joined[:k]]
                    arg = "(" + run(i + 1, close) + ")"
                    out.append("(" + _TYPE_OF.format(x=arg) + ")")
                    if _returned_bare(r, text, k_start(text, i), close):
                        # Keep the column name the query would have had.
                        out.append(" AS `" + text[k_start(text, i) : close + 1] + "`")
                    i = close + 1
                    continue
                if word in {"SHORTESTPATH", "ALLSHORTESTPATHS"}:
                    joined = "".join(out)
                    k = joined.upper().rfind(word)
                    out = [joined[:k]]
                    selector = (
                        "SHORTEST 1" if word == "SHORTESTPATH" else "ALL SHORTEST"
                    )
                    out.append(selector + " " + run(i + 1, close))
                    i = close + 1
                    continue
                if r.is_node(i, close):
                    out.append(r.node(run(i + 1, close)))
                else:
                    out.append("(" + run(i + 1, close) + ")")
                i = close + 1
                continue
            if c == "[" and i in r.pairs:
                close = r.pairs[i]
                before = _prev(text, i)
                after = _next(text, close)
                if (
                    before >= 0
                    and text[before] == "-"
                    and text[after : after + 1] == "-"
                ):
                    inner = run(i + 1, close)
                    m = _REL.match(inner)
                    if not m:
                        raise CheckoutQueryError(
                            "Unreadable relationship pattern: [" + inner + "]"
                        )
                    if not m.group("range"):
                        out.append("[" + _with_types(inner, m) + "]")
                        i = close + 1
                        continue
                    out, i = _group(r, text, out, m, close)
                    continue
                out.append("[" + run(i + 1, close) + "]")
                i = close + 1
                continue
            if c == "{" and i in r.pairs:
                close = r.pairs[i]
                out.append("{" + run(i + 1, close) + "}")
                i = close + 1
                continue
            out.append(c)
            i += 1
        return "".join(out)

    return run()


def _group(r, text, out, m, close):
    lo, hi = m.group("lo"), m.group("hi")
    if m.group("dots") is None and lo is not None:
        hi = lo
    lo = "1" if lo is None else lo
    quant = "{" + lo + "," + (hi or "") + "}"
    left = "".join(out).rstrip()
    if left.endswith("<-"):
        arrow_l, left = "<-", left[:-2]
    elif left.endswith("-"):
        arrow_l, left = "-", left[:-1]
    else:
        raise CheckoutQueryError("Variable-length relationship without an arrow")
    after = _next(text, close)
    if text.startswith("->", after):
        arrow_r, nxt = "->", after + 2
    else:
        arrow_r, nxt = "-", after + 1
    body = (m.group("var") or "") + _types(m.group("types") or "")
    if m.group("props"):
        body += " " + m.group("props")
    if m.group("where"):
        body += " WHERE " + m.group("where")
    a, b = r.fresh(), r.fresh()
    group = (
        f" (({a} WHERE {VISIBLE.format(v=a)}){arrow_l}[{body}]{arrow_r}"
        f"({b} WHERE {VISIBLE.format(v=b)})){quant} "
    )
    return [left, group], nxt


def checkout_params(repo: str, base: str, touched, visible) -> dict:
    """The parameters every rewritten query needs."""
    return {
        "__dt_repo": repo,
        "__dt_base": base,
        "__dt_touched": sorted(touched),
        "__dt_visible": sorted(visible),
    }
