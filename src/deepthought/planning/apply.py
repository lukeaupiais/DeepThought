"""Apply the mechanical part of a green plan as a patch.

Two kinds of follow-on edit are fixed by the plan and the code alone, so
the engine writes them instead of the agent:

- A member added to a record reaches the code that copies the record member
  by member (``COPIES_MEMBERS``). Each such copy gets the new member, written
  the way the copy writes its other members: the element that copies one of
  them is repeated with the member's name replaced (``height: b.height`` ->
  ``depth: b.depth``; ``Height: src.Height,`` -> ``Depth: src.Depth,``;
  ``height=b.height`` -> ``depth=b.depth``; ``height,`` -> ``depth,``).
- A parameter added to a function's header breaks its callers. A caller that
  already has a parameter of that name passes the value on: the call gets
  the name as its argument at the new parameter's position. A caller without
  one needs a decision about where the value comes from, so it is left to
  the agent.

Everything else (a widened range, a moved check, every caller that needs a
value from somewhere new) stays with the agent. The patch is a unified
diff against the plan's snapshot, built from the stored source of each
changed declaration; it reads only syntax and the graph's links, never
names, so it works the same in Python, Go, TypeScript and JavaScript.
"""

from __future__ import annotations

import difflib
import re

from . import shape as shape

_WORD = r"(?<![\w$]){}(?![\w$])"


def _cased(like, name):
    """``name`` written in the case of ``like`` (its first letter)."""
    if not like or not name:
        return name
    if like[0].isupper():
        return name[0].upper() + name[1:]
    if like[0].islower():
        return name[0].lower() + name[1:]
    return name


def _elements(text):
    """Top-level comma-separated elements of ``text`` (a record literal's
    inside), each as (start, end) offsets, brackets and strings respected."""
    out, depth, start, quote = [], 0, 0, None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append((start, i))
            start = i + 1
        i += 1
    out.append((start, len(text)))
    return out


def _literals(text, first_line, last_line):
    """The insides of the bracket pairs that open on ``first_line`` and
    close by ``last_line`` of ``text`` (lines counted from 1), innermost
    last: a record literal can sit inside a call (``create({ ... })``)."""
    lines = text.split("\n")
    if first_line < 1 or first_line > len(lines):
        return []
    begin = sum(len(x) + 1 for x in lines[: first_line - 1])
    line_end = begin + len(lines[first_line - 1])
    end = sum(len(x) + 1 for x in lines[: min(last_line, len(lines))])
    stack, out, quote = [], [], None
    for i in range(begin, len(text)):
        ch = text[i]
        if quote:
            if ch == quote and text[i - 1] != "\\":
                quote = None
            continue
        if ch in "\"'`":
            quote = ch
        elif ch in "([{":
            stack.append(i)
        elif ch in ")]}":
            if not stack:
                break
            open_at = stack.pop()
            if open_at <= line_end and i <= end + 1:
                out.append((open_at + 1, i))
            if not stack:
                break
    return sorted(out, key=lambda span: span[1] - span[0], reverse=True)


def add_member(source, first_line, last_line, names, new):
    """``source`` with ``new`` copied into the record literal that copies
    ``names`` member by member on lines ``first_line``-``last_line`` (counted
    from 1 within ``source``), or None when no element copies one of them
    under its own name, or ``new`` is already there."""
    for a, b in _literals(source, first_line, last_line):
        done = _add_in(source, a, b, names, new)
        if done is not None:
            return done
    return None


def _add_in(source, a, b, names, new):
    inside = source[a:b]
    if re.search(_WORD.format(re.escape(new)), inside, re.IGNORECASE):
        return None
    lowered = {n.lower() for n in names}
    model = None
    for s, e in _elements(inside):
        part = inside[s:e]
        key = re.match(r"\s*([A-Za-z_$][\w$]*)", part)
        if key and key.group(1).lower() in lowered:
            model = (s, e, key.group(1))
    if model is None:
        return None
    s, e, old = model
    element = inside[s:e]
    clone = re.sub(
        _WORD.format(re.escape(old)),
        lambda m: _cased(m.group(0), new),
        element,
        flags=re.IGNORECASE,
    )
    # One element per line: repeat its line; otherwise insert inline.
    lead = element[: len(element) - len(element.lstrip())]
    if "\n" in lead:
        indent = lead[lead.rfind("\n") + 1 :]
        body = clone.strip()
        rest = inside[e:]
        trailing = rest.startswith(",")
        if trailing:
            insert_at = a + e + 1
            text = "\n" + indent + body + ","
        else:
            insert_at = a + s + len(element.rstrip())
            text = ",\n" + indent + body
        return source[:insert_at] + text + source[insert_at:]
    insert_at = a + s + len(element.rstrip())
    return source[:insert_at] + ", " + clone.strip() + source[insert_at:]


def pass_argument(line, callee, index, name):
    """``line`` with ``name`` passed as argument ``index`` (0-based) of the
    first call of ``callee`` on it, or None when the call has fewer than
    ``index`` arguments or is not on the line."""
    found = re.search(_WORD.format(re.escape(callee)) + r"\s*(?:<[^()]*>)?\s*\(", line)
    if not found:
        return None
    open_at = found.end() - 1
    depth, close = 0, None
    for i in range(open_at, len(line)):
        if line[i] == "(":
            depth += 1
        elif line[i] == ")":
            depth -= 1
            if depth == 0:
                close = i
                break
    if close is None:
        return None
    inside = line[open_at + 1 : close]
    args = [] if not inside.strip() else _elements(inside)
    if index > len(args):
        return None
    if index == len(args):
        at = close
        text = (", " if args else "") + name
    else:
        s = args[index][0]
        at = open_at + 1 + s + (len(inside[s:]) - len(inside[s:].lstrip()))
        text = name + ", "
    return line[:at] + text + line[at:]


def added_parameters(old, new):
    """``(index, name)`` of each parameter the header ``new`` has that
    ``old`` has not, by name, with no default value; [] when either header
    has no parameter list."""
    a, b = shape._header(old), shape._header(new)
    if a is None or b is None:
        return []
    had = {_param_name(p) for p in shape._split_top(a[1])}
    out = []
    for i, p in enumerate(shape._split_top(b[1])):
        n = _param_name(p)
        if n and n not in had and "=" not in p and "?" not in p.split(":")[0]:
            out.append((i, n))
    return out


def _param_name(param):
    p = param.strip().lstrip("*&.").strip()
    found = re.match(r"[A-Za-z_$][\w$]*", p)
    return found.group(0) if found else ""


def caller_has(source, name):
    """Whether the header on the first line(s) of ``source`` has a
    parameter named ``name``."""
    head = (source or "").split("{")[0].split(":\n")[0]
    parsed = shape._header(head)
    if parsed is None:
        return False
    return any(_param_name(p) == name for p in shape._split_top(parsed[1]))


def diff(path, start_line, old, new):
    """A unified diff hunk for one declaration's source replaced, with the
    file's own line numbers."""
    a, b = old.split("\n"), new.split("\n")
    out = []
    for group in difflib.SequenceMatcher(None, a, b).get_grouped_opcodes(2):
        i1, i2 = group[0][1], group[-1][2]
        j1, j2 = group[0][3], group[-1][4]
        out.append(f"@@ -{start_line + i1},{i2 - i1} +{start_line + j1},{j2 - j1} @@")
        for tag, x1, x2, y1, y2 in group:
            if tag == "equal":
                out.extend(" " + x for x in a[x1:x2])
                continue
            out.extend("-" + x for x in a[x1:x2])
            out.extend("+" + y for y in b[y1:y2])
    return out


def patch(changes):
    """One unified diff for ``changes``: (path, start_line, old, new)
    per declaration, grouped by file in path order."""
    by = {}
    for path, start, old, new in changes:
        by.setdefault(path, []).append((start, old, new))
    lines = []
    for path in sorted(by):
        lines += [f"--- a/{path}", f"+++ b/{path}"]
        for start, old, new in sorted(by[path]):
            lines += diff(path, start, old, new)
    return "\n".join(lines) + ("\n" if lines else "")


# ------------------------------------------------ steps for the refactor tool


def _param_parts(param):
    """(name, type, default) of one parameter as a header writes it, in
    Python (``x: int = 1``), TypeScript (``x?: T = d``), JavaScript
    (``x = 1``) or Go (``x int``)."""
    text = param.strip()
    default = None
    head, eq, rest = text.partition("=")
    if eq and not rest.startswith(">") and not head.endswith(("<", ">", "!")):
        text, default = head.strip(), rest.strip()
    name = _param_name(text)
    after = text[text.find(name) + len(name) :].strip() if name else ""
    optional = after.startswith("?")
    after = after.lstrip("?").strip()
    if after.startswith(":"):
        kind = after[1:].strip() or None
    else:
        kind = after or None
    if optional and default is None:
        default = "undefined"
    return name, kind, default


def parameter_requests(file, line, name, old, new, arguments=None, callers=None):
    """Refactor requests (as dicts) for the parameters header ``new``
    adds to or removes from ``old``: a removed parameter is removed with
    every argument passed for it; an added one is added when the header
    gives it a default (calls stay as they are) or the step's
    ``arguments`` say what calls pass for it: {parameter: value} for every
    call, or {parameter: {caller: value, "*": value for the other
    callers}}, a caller named as the graph names it. ``callers`` gives
    each named caller's (file, first line, last line). Without either,
    an added parameter is left to the agent, since where each caller's
    value comes from is a choice. Returns (requests, left)."""
    a, b = shape._header(old), shape._header(new)
    if a is None or b is None:
        return [], []
    before = [_param_parts(p) for p in shape._split_top(a[1]) if p.strip()]
    after = [_param_parts(p) for p in shape._split_top(b[1]) if p.strip()]
    had = [p[0] for p in before]
    has = [p[0] for p in after]
    arguments, callers = arguments or {}, callers or {}
    requests, left = [], []
    for gone in [n for n in had if n and n not in has]:
        requests.append(
            {
                "op": "remove_parameter",
                "file": file,
                "line": line,
                "name": name,
                "parameter": {"name": gone},
            }
        )
    for i, (pname, kind, default) in enumerate(after):
        if not pname or pname in had:
            continue
        given = arguments.get(pname)
        value, values, unknown = None, [], []
        if isinstance(given, dict):
            value = given.get("*")
            for caller, passed in sorted(given.items()):
                if caller == "*":
                    continue
                if caller not in callers:
                    unknown.append(caller)
                    continue
                at, first, last = callers[caller]
                values.append(
                    {"file": at, "first": first, "last": last, "value": str(passed)}
                )
        elif given is not None:
            value = str(given)
        if unknown:
            left.append(
                f"{name} gains {pname}: the graph holds no code named "
                + ", ".join(unknown)
            )
            continue
        if default is None and value is None and not values:
            left.append(
                f"{name} gains {pname}: each caller's value is a choice "
                "(give it in the step's arguments)"
            )
            continue
        parameter = {"name": pname, "type": kind, "default": default, "index": i}
        if value is not None:
            parameter["value"] = value
        if values:
            parameter["values"] = values
        requests.append(
            {
                "op": "add_parameter",
                "file": file,
                "line": line,
                "name": name,
                "parameter": parameter,
            }
        )
    return requests, left
