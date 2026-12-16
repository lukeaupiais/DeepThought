"""PostgreSQL LISTEN/NOTIFY channels, in SQL files and in the SQL text of
Python, Go, JavaScript and TypeScript code.

A channel is a destination of broker ``pg-notify``. PostgreSQL's own
statements decide the role, whichever language or driver runs them:

- ``NOTIFY channel [, payload]`` and the function ``pg_notify(channel,
  payload)`` publish;
- ``LISTEN channel`` consumes.

A channel written as an identifier follows SQL's identifier rules: unquoted
it is folded to lower case, double-quoted it is kept as written. The text
``pg_notify`` is given is the channel as written. So ``NOTIFY Jobs``,
``NOTIFY "jobs"`` and ``pg_notify('jobs', ...)`` meet ``LISTEN jobs``.

In code, a site is a call argument whose text (folded like every other
destination: literals, constants, templates, and parameters of the function
around it fixed by its calls) is such a statement: the whole text for
``LISTEN``/``NOTIFY``, any text calling ``pg_notify``. A ``pg_notify``
channel given as a bound parameter (``$1``, ``?``, ``%s``, ``:name``,
``%(name)s``, ``@name``) is the value the call passes for it: an element of
the list, tuple or array literal after the SQL, the entry of the dict or
object literal of that name, or, for drivers taking the values as further
arguments, that argument. A lower-case ``listen``/``notify`` statement counts
only in a file that imports a SQL client (data_contracts' lists), since the
words are common in prose. Test files are not read.

A listener registered through a driver API rather than a ``LISTEN``
statement is read where the language's type facts resolve the call to the
driver: asyncpg's ``Connection.add_listener(channel, callback)`` (scip-python)
and pgxlisten's ``Listener.Handle(channel, handler)`` (go/types, in
``messaging.extract_go``). In SQL
files (migrations, schema dumps: trigger functions) every ``NOTIFY`` and
``pg_notify`` with a literal channel publishes, and ``LISTEN`` consumes.

A channel that is not fixed (``pg_notify(TG_ARGV[0], ...)``, a variable) is
recorded unread.
"""

import re

from ..routes.http import PLACEHOLDER

BROKER = "pg-notify"
CLIENT_SQL = "postgres-sql"
CLIENT_SQL_FILE = "postgres-sql-file"
CLIENT_ASYNCPG = "asyncpg"
CLIENT_PGXLISTEN = "pgxlisten"
# pgxlisten's import path: Listener.Handle(channel, handler) LISTENs.
GO_LISTENER = "github.com/jackc/pgxlisten"

# A channel identifier: double-quoted (with "" for a quote) or plain, in
# which folded text not fixed (PLACEHOLDER) may stand.
_IDENTIFIER = r'"(?:[^"]|"")+"|[^\W\d$]?[\w$\x00]+'
_STATEMENT = re.compile(
    rf"^\s*(LISTEN|NOTIFY)\s+({_IDENTIFIER})\s*(?:,[\s\S]*)?$", re.IGNORECASE
)
# pg_notify's channel argument: a string literal, a bound parameter, or
# folded text not fixed.
_PG_NOTIFY = re.compile(r"\bpg_notify\s*\(\s*", re.IGNORECASE)
_LITERAL = re.compile(r"'((?:[^']|'')*)'")
_POSITIONAL = re.compile(r"\$(\d+)")
_NAMED = re.compile(r"(?<![:\w]):(\w+)|%\((\w+)\)s|@(\w+)")
_ANONYMOUS = re.compile(r"\?|%s")
# Any bound parameter marker, for counting anonymous ones before a site.
_MARKERS = re.compile(r"'(?:[^']|'')*'|\?|%s")
# What may come right before a statement in an SQL file.
_STATEMENT_START = re.compile(
    r"(?:\A|;|\$\w*\$|\b(?:BEGIN|THEN|ELSE|LOOP|DO))\s*\Z", re.IGNORECASE
)
# Quick gate: text that may hold a site.
_GATE = re.compile(rb"(?i)\b(?:listen|notify|pg_notify|add_listener)\b")
_ASYNCPG_LISTENER = re.compile(
    r"^scip-python python \S+ \S+ `asyncpg\.connection`/Connection#add_listener\(\)\.$"
)
_CALLS = {
    "python": ("call",),
    "go": ("call_expression",),
    "javascript": ("call_expression",),
    "typescript": ("call_expression",),
}
_LISTS = (
    "list",
    "tuple",
    "array",
    "composite_literal",
)
_MAPS = ("dictionary", "object")


def may_hold(content):
    """Whether a file's text may hold a LISTEN/NOTIFY site."""
    return _GATE.search(content) is not None


def channel(identifier):
    """The channel an SQL identifier names: quoted as written, else lower
    case."""
    if identifier.startswith('"') and identifier.endswith('"'):
        return identifier[1:-1].replace('""', '"')
    return identifier.lower()


def _split(text):
    """The statements of an SQL text, split at semicolons outside quotes
    and comments."""
    statements, start, quote, i = [], 0, None, 0
    while i < len(text):
        c = text[i]
        if quote is not None:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        elif c == ";":
            statements.append(text[start:i])
            start = i + 1
        i += 1
    statements.append(text[start:])
    return statements


def _uncommented(text):
    """``text`` with SQL comments blanked (line structure kept)."""
    out, quote, i = [], None, 0
    while i < len(text):
        c = text[i]
        if quote is not None:
            out.append(c)
            if c == quote:
                quote = None
            i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
            i += 1
        elif text.startswith("--", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            out.append(" " * (end - i))
            i = end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end < 0 else end + 2
            out.append(re.sub(r"[^\n]", " ", text[i:end]))
            i = end
        else:
            out.append(c)
            i += 1
    return "".join(out)


def statements(text, lower_case=True):
    """[(role, kind, value, offset)] of the LISTEN/NOTIFY sites of an SQL
    text: kind "channel" with the channel (PLACEHOLDER where not fixed),
    "position" with a 0-based bound parameter index, "name" with a named
    parameter, or "unread" for a pg_notify channel that is an expression.
    ``lower_case`` False counts only upper-case LISTEN/NOTIFY keywords."""
    found = []
    offset = 0
    for statement in _split(text):
        match = _STATEMENT.match(statement)
        if match is not None and (lower_case or match.group(1).isupper()):
            role = "consume" if match.group(1).lower() == "listen" else "publish"
            found.append(
                (role, "channel", channel(match.group(2)), offset + match.start(2))
            )
        offset += len(statement) + 1
    found.extend(_pg_notify_sites(text))
    return found


def _pg_notify_sites(text):
    """[("publish", kind, value, offset)] of the pg_notify calls of a text."""
    found = []
    for match in _PG_NOTIFY.finditer(text):
        rest = text[match.end() :]
        literal = _LITERAL.match(rest)
        position = _POSITIONAL.match(rest)
        named = _NAMED.match(rest)
        anonymous = _ANONYMOUS.match(rest)
        if literal is not None:
            after = rest[literal.end() :].lstrip()
            if after.startswith(("||", "::")) and not after.startswith("::text"):
                found.append(("publish", "unread", None, match.start()))
                continue
            found.append(
                (
                    "publish",
                    "channel",
                    literal.group(1).replace("''", "'"),
                    match.start(),
                )
            )
        elif rest.startswith(PLACEHOLDER):
            found.append(("publish", "channel", PLACEHOLDER, match.start()))
        elif position is not None:
            found.append(
                ("publish", "position", int(position.group(1)) - 1, match.start())
            )
        elif named is not None:
            name = next(g for g in named.groups() if g)
            found.append(("publish", "name", name, match.start()))
        elif anonymous is not None:
            before = [
                m.group(0)
                for m in _MARKERS.finditer(text[: match.end()])
                if not m.group(0).startswith("'")
            ]
            found.append(("publish", "position", len(before), match.start()))
        else:
            found.append(("publish", "unread", None, match.start()))
    return found


# -- SQL files ---------------------------------------------------------------


def sql_file_sites(text):
    """[(role, channel or None, line, column)] of one SQL file: channel None
    for a pg_notify whose channel is not a literal."""
    text = _uncommented(text)
    sites = []
    for match in re.finditer(
        rf"\b(LISTEN|NOTIFY)\s+({_IDENTIFIER})\s*(?=[,;]|$)",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        before = text[: match.start()]
        # Only a statement: at the start, or after the end of a statement,
        # a block or branch opening, or a function body's dollar quote (a
        # column named "notify" is none of these).
        if not _STATEMENT_START.search(before):
            continue
        role = "consume" if match.group(1).lower() == "listen" else "publish"
        name = match.group(2)
        if PLACEHOLDER in name:
            continue
        line = before.count("\n") + 1
        column = match.start() - (before.rfind("\n") + 1)
        sites.append((role, channel(name), line, column))
    for _, kind, value, offset in _pg_notify_sites(text):
        before = text[:offset]
        line = before.count("\n") + 1
        column = offset - (before.rfind("\n") + 1)
        sites.append(("publish", value if kind == "channel" else None, line, column))
    return sites


class _Position:
    def __init__(self, row, column):
        self.row, self.column = row, column

    def __getitem__(self, index):
        return (self.row, self.column)[index]


class _Point:
    """Where a site of a file no parser reads is: what ``_Sites`` reads of
    a syntax node."""

    def __init__(self, line, column):
        self.start_point = _Position(line - 1, column)
        self.end_point = self.start_point


class _Root:
    root_node = None


def sql_file_endpoints(file, text, repository_id, definitions):
    """(MessageEndpoints, MessageUnreads) of one SQL file."""
    from .messaging import MessageUnread, _Sites

    sites = _Sites(_Root(), text, repository_id, file, definitions)
    for role, name, line, column in sql_file_sites(text):
        if name is None:
            sites.unread.append(
                MessageUnread(file, line, role, "destination_not_literal")
            )
            continue
        sites.add(_Point(line, column), role, BROKER, name, CLIENT_SQL_FILE)
    return sites.endpoints, sites.unread


# -- code --------------------------------------------------------------------


def _arguments(call, language):
    """The argument nodes of a call (a tagged template's template)."""
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return []
    if arguments.type == "template_string":
        return [arguments]
    return [c for c in arguments.named_children if c.type != "comment"]


def _following(argument, calls):
    """The arguments after ``argument`` in its call; when there are none
    and its call is itself an argument (``execute(text(sql), params)``),
    those after that call."""
    parent = argument.parent
    if parent is None or parent.type == "call_expression":
        return []
    siblings = [c for c in parent.named_children if c.type != "comment"]
    index = next((i for i, c in enumerate(siblings) if c.id == argument.id), None)
    if index is None:
        return []
    after = siblings[index + 1 :]
    if after:
        return after
    call = parent.parent
    if call is not None and call.type in calls and call.parent is not None:
        if call.parent.type in ("argument_list", "arguments"):
            return _following(call, calls)
    return []


def _element(items, index):
    return items[index] if 0 <= index < len(items) else None


def _parameter(following, kind, value, content):
    """The node a bound parameter takes its value from, or None."""
    if not following:
        return None
    first = following[0]
    if first.type == "keyword_argument":
        return None
    if kind == "position":
        if first.type in _LISTS:
            body = first
            if first.type == "composite_literal":
                body = first.child_by_field_name("body")
                if body is None:
                    return None
            items = [
                c
                for c in body.named_children
                if c.type not in ("comment", "literal_element")
                or c.type == "literal_element"
            ]
            item = _element(items, value)
            if item is not None and item.type == "literal_element":
                item = item.named_children[0] if item.named_children else None
            return item
        return _element(following, value)
    if kind == "name" and first.type in _MAPS:
        for pair in first.named_children:
            if pair.type != "pair":
                continue
            key = pair.child_by_field_name("key")
            if key is None:
                continue
            text = content[key.start_byte : key.end_byte].decode("utf-8", "replace")
            if text.strip("'\"`") == value:
                return pair.child_by_field_name("value")
    return None


def endpoints(
    file,
    language,
    tree,
    content,
    repository_id,
    definitions,
    indexed=None,
    calls_of=None,
    sql_client=False,
):
    """(MessageEndpoints, MessageUnreads) of one source file's LISTEN/NOTIFY
    sites. ``sql_client`` says whether the file imports a SQL client (then
    lower-case statements count too)."""
    from ..values.folding import Folder
    from .messaging import MessageUnread, _Sites
    from ..jobs.python_jobs import _at, _walk

    sites = _Sites(tree, content, repository_id, file, definitions)
    sites.calls_of = calls_of
    folder = Folder(language, sites.root, content)
    calls = _CALLS[language]
    seen = set()
    for call in _walk(sites.root):
        if call.type not in calls:
            continue
        if (
            language == "python"
            and indexed is not None
            and (function := call.child_by_field_name("function")) is not None
            and function.type == "attribute"
        ):
            name = function.child_by_field_name("attribute")
            if any(
                _ASYNCPG_LISTENER.match(s) for s in _at(indexed.symbols, file, name)
            ):
                arguments = _arguments(call, language)
                if arguments and arguments[0].type != "keyword_argument":
                    first = arguments[0]
                    sites.add_folded(
                        call,
                        "consume",
                        BROKER,
                        lambda f, n=first: f.evaluate(n),
                        CLIENT_ASYNCPG,
                        folder,
                    )
                continue
        for argument in _arguments(call, language):
            if argument.type == "keyword_argument":
                argument = argument.child_by_field_name("value")
                if argument is None:
                    continue
            if argument.id in seen:
                continue
            raw = content[argument.start_byte : argument.end_byte]
            if argument.type not in (
                "identifier",
                "attribute",
                "member_expression",
                "selector_expression",
            ) and not may_hold(raw):
                continue
            seen.add(argument.id)
            text = folder.evaluate(argument)
            if not text or text == PLACEHOLDER:
                continue
            found = statements(text, lower_case=sql_client)
            if not found:
                continue
            following = None
            for role, kind, value, _ in found:
                line = call.start_point[0] + 1
                if kind == "unread":
                    sites.unread.append(
                        MessageUnread(file, line, role, "destination_not_literal")
                    )
                    continue
                if kind == "channel":
                    if PLACEHOLDER not in value:
                        sites.add(call, role, BROKER, value, CLIENT_SQL)
                        continue
                    # Folded again with the function's callers in place.
                    sites.add_folded(
                        call,
                        role,
                        BROKER,
                        lambda f, n=argument, r=role: _channel_of(f.evaluate(n), r),
                        CLIENT_SQL,
                        folder,
                    )
                    continue
                if following is None:
                    following = _following(argument, calls)
                node = _parameter(following, kind, value, content)
                if node is None:
                    sites.unread.append(
                        MessageUnread(file, line, role, "destination_not_literal")
                    )
                    continue
                sites.add_folded(
                    call,
                    role,
                    BROKER,
                    lambda f, n=node: f.evaluate(n),
                    CLIENT_SQL,
                    folder,
                )
    return sites.endpoints, sites.unread


def _channel_of(text, role):
    """The channel of the first ``role`` site of an SQL text, PLACEHOLDER
    when it is not fixed."""
    for found_role, kind, value, _ in statements(text):
        if found_role == role and kind == "channel":
            return value
    return PLACEHOLDER
