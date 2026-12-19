"""The two questions an agent otherwise asks the shell, answered from the graph.

``outline(file)``: what a file declares, each declaration with its lines, its
header and how many places outside the file use it (instead of grepping the
file for ``def``/``func``/``class`` lines and reading ranges).

``code(subject)``: the code of one declaration, with its line numbers
(instead of printing a range of a file to find where the declaration starts
and ends).

``users(subject)``: every place outside the declaration itself that uses it
(or, for a type, any of its members), each with the line of code where the use
happens (instead of
grepping the code base for the name and opening each hit).

Both read only what the index stores for every language alike: declarations
with their positions, header and text, and the links between them with the
line each link comes from. Answers are text shaped like the shell's: one hit
per line, ``file:line``, then what is there.
"""

from __future__ import annotations

import re

from ..core.source_roles import source_roles

# From a user to what it uses: the links ``getBlastRadius`` follows, minus
# links to packages (they have no line in this code base to show).
USES = (
    "CALLS|INHERITS_FROM|IMPLEMENTS|DISPATCHES_TO|USES_FIXTURE|REQUESTS"
    "|CONSUMES|READS|REFERENCES_TABLE|CARRIES|READS_COLUMN|USES_TYPE"
    "|SIGNATURE_USES|REFERENCES_FUNCTION|READS_FIELD|WRITES_FIELD|READS_VALUE"
    "|WRITES_VALUE|GENERATED_FROM"
)
# A code line in an answer is cut to this many characters.
LINE_CHARS = 120

OUTLINE = (
    "MATCH (s:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "file_path: $file}) "
    "WHERE s.start_line IS NOT NULL "
    "RETURN s.start_line AS line, s.end_line AS end, s.kind AS kind, "
    "s.name AS name, s.signature AS header, "
    "COUNT { MATCH (u)-[:" + USES + "]->(s) "
    "WHERE coalesce(u.file_path, u.path) <> s.file_path } AS used_from "
    "ORDER BY line, end DESC"
)

_AT = (
    "MATCH (t:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id, "
    "file_path: $file}) WHERE t.start_line <= $line <= t.end_line "
    "WITH t ORDER BY t.end_line - t.start_line LIMIT 1 "
)
_NAMED = (
    "MATCH (t:Symbol {repo_url: $repo_url, snapshot_id: $snapshot_id}) "
    "WHERE t.name = $name OR t.name ENDS WITH '.' + $name "
)
_USERS = (
    "OPTIONAL MATCH (t)-[:CONTAINS]->(m:Symbol) "
    "WITH t, [t] + collect(m) AS targets UNWIND targets AS m "
    "MATCH (u)-[r:" + USES + "]->(m) "
    "WITH t, m, u, r, coalesce(u.file_path, u.path) AS file, "
    "coalesce(u.source_start_line, u.start_line) AS start "
    "WHERE file IS NOT NULL AND NOT (file = t.file_path "
    "AND u.start_line >= t.start_line AND u.end_line <= t.end_line) "
    "RETURN t.name AS subject, t.file_path AS subject_file, "
    "t.start_line AS subject_line, m.name AS what, type(r) AS how, file, "
    "coalesce(r.line, u.start_line) AS line, u.name AS user, "
    "CASE WHEN u.source_code IS NOT NULL AND r.line IS NOT NULL "
    "AND start IS NOT NULL AND r.line >= start "
    "THEN split(u.source_code, '\\n')[r.line - start] END AS code "
    "ORDER BY file, line"
)


def _subject(subject):
    """``path/to/file.py:42`` -> (file, line); a bare name -> (None, name)."""
    match = re.fullmatch(r"(.+):(\d+)", subject.strip())
    if match:
        return match.group(1), int(match.group(2))
    return None, subject.strip()


def _cut(text):
    words = " ".join((text or "").split())
    if len(words) > LINE_CHARS:
        words = words[: LINE_CHARS - 3] + "..."
    return words


def outline_text(file, rows, truncated=False):
    """``svc/order.py: 4 declarations`` then one line per declaration,
    members indented under what holds them and fields named on their
    holder's line."""
    if not rows:
        return (
            f"{file}: no declarations in the graph. Check the path is relative "
            "to the repository root, as getBlastRadius and queryGraph give it."
        )
    out, fields, held = [], {}, []  # held: (end line, index in out)
    shown = 0
    for r in rows:
        while held and r["line"] > held[-1][0]:
            held.pop()
        used = r.get("used_from") or 0
        if r.get("kind") == "Field" and held:
            name = r["name"].split(".")[-1]
            fields.setdefault(held[-1][1], []).append(
                f"{name} (used from {used})" if used else name
            )
            continue
        shown += 1
        indent = "  " * len(held)
        span = f"L{r['line']}-{r['end']}" if r.get("end") else f"L{r['line']}"
        header = _cut(r.get("header")) if r.get("header") else r["name"]
        if r["name"].split(".")[-1] not in header:
            header = f"{r['name']} {header}"
        kind = r.get("kind") or ""
        # A header that already starts with its kind ("class Signer:") says it.
        if not kind or kind.lower() in header.lower().split()[:2]:
            kind = ""
        else:
            kind += " "
        tail = f" (used from {used} place(s) in other files)" if used else ""
        out.append(f"{indent}{span} {kind}{header}{tail}")
        if r.get("end") and r["end"] > r["line"]:
            held.append((r["end"], len(out) - 1))
    for at, names in fields.items():
        out[at] += "; fields: " + ", ".join(names)
    head = f"{file}: {shown} declaration(s)" + (
        " (the file holds more; ask uses=file:line for one of them)"
        if truncated
        else ""
    )
    return "\n".join([head] + out)


def users_text(subject, rows, truncated=False):
    """``Order.total (svc/order.py:12) is used at 7 place(s) in 4 file(s):``
    then ``file:line user [how what]: code`` per use."""
    if not rows:
        return (
            f"{subject}: the graph holds no uses. Give file:line of the "
            "declaration (as outline lists it), or a name it declares."
        )
    subjects = sorted(
        {(r["subject"], r["subject_file"], r["subject_line"]) for r in rows}
    )
    names = "; ".join(f"{n} ({f}:{line})" for n, f, line in subjects[:3])
    if len(subjects) > 3:
        names += f" and {len(subjects) - 3} more declaration(s) of that name"
    seen = {}
    for r in rows:
        key = (r["file"], r["line"], r["user"])
        hit = seen.setdefault(key, {"row": r, "how": set()})
        what = r["what"].split(".")[-1]
        hit["how"].add(f"{r['how'].lower()} {what}")
    # Code first, then tests: a capped list keeps the code that uses it.
    seen = dict(
        sorted(seen.items(), key=lambda item: "test" in source_roles(item[0][0]))
    )
    files = {f for f, _, _ in seen}
    total = f"{'more than ' if truncated else ''}{len(seen)}"
    shown = list(seen.items())[:USES_SHOWN]
    out = [
        f"{names} is used at {total} place(s) in {len(files)} file(s)"
        + (
            f"; the first {len(shown)} are shown, code before tests, uses=file:line of one "
            "member narrows it"
            if len(shown) < len(seen) or truncated
            else ""
        )
        + ":"
    ]
    for (file, line, user), hit in shown:
        code = _cut(hit["row"].get("code"))
        how = ", ".join(sorted(hit["how"]))
        out.append(f"{file}:{line} {user} [{how}]" + (f": {code}" if code else ""))
    return "\n".join(out)


_CODE = (
    "RETURN t.name AS name, t.kind AS kind, t.file_path AS file, "
    "t.start_line AS line, t.end_line AS end, "
    "coalesce(t.source_start_line, t.start_line) AS code_start, "
    "t.source_code AS code ORDER BY file, line"
)
# A bare name declared in more places than this lists them instead of
# printing each one's code.
CODE_SHOWN = 3
# A declaration longer than this is shown this many lines at a time: around
# the line asked for, else from its start (a reply over a client's output
# limit is cut in the middle, and the agent asks again for the same text).
CODE_LINES = 200


def code_text(subject, rows, at=None):
    """Each declaration ``subject`` names: ``file:start-end kind name`` then
    its code, one numbered line each, as ``nl``/``sed -n`` would print it.
    Of a declaration over ``CODE_LINES`` lines, the ``CODE_LINES`` around
    line ``at`` (or its first), with how to ask for others."""
    rows = [r for r in rows if r.get("code")]
    if not rows:
        return (
            f"{subject}: the graph holds no code for it. Give file:line of the "
            "declaration (as outline lists it), or a name it declares."
        )
    if len(rows) > CODE_SHOWN:
        listed = "\n".join(
            f"{r['file']}:{r['line']} {r.get('kind') or ''} {r['name']}".replace(
                "  ", " "
            )
            for r in rows
        )
        return (
            f"{subject} names {len(rows)} declarations; give code=file:line of "
            f"one:\n{listed}"
        )
    out = []
    for r in rows:
        start = r.get("code_start") or r["line"]
        lines = r["code"].split("\n")
        span = f"{r['line']}-{r['end']}" if r.get("end") else str(r["line"])
        kind = f"{r['kind']} " if r.get("kind") else ""
        out.append(f"{r['file']}:{span} {kind}{r['name']}")
        first = 0
        if len(lines) > CODE_LINES:
            if isinstance(at, int) and at > start:
                first = max(
                    0, min(at - start - CODE_LINES // 2, len(lines) - CODE_LINES)
                )
            last = first + CODE_LINES
            out.append(
                f"{len(lines)} lines; showing {start + first}-{start + last - 1}. "
                f"For others, code={r['file']}:N shows the {CODE_LINES} around "
                "line N."
            )
            lines = lines[first:last]
        out += [f"{start + first + i}\t{text}" for i, text in enumerate(lines)]
    return "\n".join(out)


# At most this many rows are read: declarations of one file, or uses of one
# subject. Uses are shown up to ``USES_SHOWN`` places with the total.
ROWS = 600
USES_SHOWN = 100


async def _rows(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query + " LIMIT $rows", {**params, "rows": ROWS + 1})
        rows = await result.data()
    return rows[:ROWS], len(rows) > ROWS


async def outline(service, repo_url, snapshot_id, file):
    rows, more = await _rows(
        service, OUTLINE, repo_url=repo_url, snapshot_id=snapshot_id, file=file
    )
    return outline_text(file, rows, more)


async def users(service, repo_url, snapshot_id, subject):
    file, at = _subject(subject)
    if file is not None:
        query, params = _AT + _USERS, {"file": file, "line": at}
    else:
        query, params = _NAMED + _USERS, {"name": at}
    rows, more = await _rows(
        service, query, repo_url=repo_url, snapshot_id=snapshot_id, **params
    )
    return users_text(subject, rows, more)


async def code(service, repo_url, snapshot_id, subject):
    file, at = _subject(subject)
    if file is not None:
        query, params = _AT + _CODE, {"file": file, "line": at}
    else:
        query, params = _NAMED + "WITH t " + _CODE, {"name": at}
    rows, _ = await _rows(
        service, query, repo_url=repo_url, snapshot_id=snapshot_id, **params
    )
    return code_text(subject, rows, at if file is not None else None)
