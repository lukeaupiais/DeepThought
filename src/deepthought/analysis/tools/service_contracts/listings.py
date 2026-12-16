"""Literal collections that list routes or settings by their names.

Code often keeps a fixed list of the routes or settings it treats one way:
the paths a login check lets through, the routes served on a second
domain, the settings a service passes on to a child process, the
variables a deployment file sets. Nothing calls through such a list, so
no reader links it, yet a new route or setting of the same kind is
usually meant to be added to it, and forgetting to is a common follow-up
fix.

This pass finds such lists from their syntax alone, the same in Python,
Go, TypeScript and JavaScript: a list, tuple, set, array or composite
literal (and the values of a map or object literal, nested to any depth),
whose entries are string or regular-expression literals. The caller keeps
a collection only when its entries name what the graph holds (an HTTP
route's path, matched as a path, a prefix, a glob or a regular
expression, or an environment variable's name), so a list of anything
else is never kept. A deployment file (Compose, Kubernetes, dotenv) is a
list of the variables it sets.
"""

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

from deepthought.core.tools.evidence import EvidenceRule, register_rule

from .routes.http import PLACEHOLDER
from .values.folding import Folder, text

RULE = register_rule(
    EvidenceRule(
        "service-contracts.literal-listing",
        "pattern_matched",
        "A literal collection (or a deployment file) whose entries name the "
        "routes or environment variables it is linked to, by path, prefix, "
        "glob, regular expression or exact name.",
    )
)

# Collection literals, by language.
_COLLECTIONS = {
    "python": ("list", "tuple", "set", "dictionary"),
    "go": ("composite_literal",),
    "javascript": ("array", "object"),
    "typescript": ("array", "object"),
}
_STRINGS = {
    "python": ("string", "concatenated_string"),
    "go": ("interpreted_string_literal", "raw_string_literal"),
    "javascript": ("string", "template_string"),
    "typescript": ("string", "template_string"),
}
_CALLS = {
    "python": "call",
    "go": "call_expression",
    "javascript": "call_expression",
    "typescript": "call_expression",
}
# Entries read from one collection, at most.
_ENTRY_LIMIT = 500
_SHOWN = 12
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VARIABLE = re.compile(r"^(?:\{.*\}|:.+|\[.*\]|<.*>|\$\{.*\}|\*+)$")


@dataclass(frozen=True)
class Collection:
    file: str
    line: int
    column: int  # 0-based
    end_line: int
    entries: tuple  # ((text, is_pattern), ...)


@dataclass(frozen=True)
class Listing:
    file: str
    line: int
    column: int
    end_line: int
    kind: str  # route | environment
    entries: tuple  # the entries' texts, as written
    listed: tuple  # (target id, entry text) pairs
    source: str = "code"  # code | deployment


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _string(folder, node, language):
    if node.type not in _STRINGS[language]:
        return None
    try:
        value = folder.evaluate(node)
    except Exception:  # noqa: BLE001 - a string we cannot fold is no entry
        return None
    if not isinstance(value, str) or PLACEHOLDER in value:
        return None
    return value


def _elements(node, language):
    """The element nodes of a collection literal, and whether each is a key."""
    if language == "go":
        body = (
            node if node.type == "literal_value" else node.child_by_field_name("body")
        )
        if body is None:
            return
        for element in body.named_children:
            if element.type == "keyed_element":
                parts = [c for c in element.named_children if c.type != "comment"]
                if len(parts) == 2:
                    yield _unwrap(parts[0]), True
                    yield _unwrap(parts[1]), False
            elif element.type == "literal_element":
                yield _unwrap(element), False
            elif element.type == "literal_value":
                yield element, False
        return
    for element in node.named_children:
        if element.type == "pair":
            key = element.child_by_field_name("key")
            value = element.child_by_field_name("value")
            if key is not None:
                yield key, True
            if value is not None:
                yield value, False
        elif element.type not in ("comment", "spread_element", "dictionary_splat"):
            yield element, False


def _unwrap(node):
    if node.type == "literal_element" and node.named_children:
        return node.named_children[0]
    return node


def _entries(node, language, folder, collections, found):
    """Append to ``found`` the string and pattern entries of the collection
    ``node``, reading nested collections as part of it."""
    for element, is_key in _elements(node, language):
        if len(found) >= _ENTRY_LIMIT:
            return
        if element.type in collections or element.type == "literal_value":
            # A nested collection is part of this one (a Go value nested
            # without its type is a ``literal_value``).
            if not is_key:
                _entries(element, language, folder, collections, found)
            continue
        if element.type == "regex":
            pattern = element.child_by_field_name("pattern")
            if pattern is not None:
                found.append((text(pattern, folder.content), True))
            continue
        value = _string(folder, element, language)
        if value is not None:
            found.append((value, False))
            continue
        if not is_key and element.type == _CALLS[language]:
            # A pattern compiled where it is listed: a call whose one
            # argument is a string.
            arguments = element.child_by_field_name("arguments")
            named = [
                a
                for a in (arguments.named_children if arguments is not None else ())
                if a.type != "comment"
            ]
            if len(named) == 1:
                value = _string(folder, named[0], language)
                if value is not None:
                    found.append((value, True))


def collections(sources):
    """The outermost collection literals of ``sources`` ((language, file,
    content, tree)) holding two or more string or pattern entries."""
    out = []
    for language, file, content, tree in sources:
        kinds = _COLLECTIONS.get(language)
        if kinds is None or tree is None:
            continue
        folder = None
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in kinds:
                if folder is None:
                    folder = Folder(language, tree.root_node, content)
                found = []
                _entries(node, language, folder, kinds, found)
                if len(found) >= 2:
                    out.append(
                        Collection(
                            file,
                            node.start_point.row + 1,
                            node.start_point.column,
                            node.end_point.row + 1,
                            tuple(found),
                        )
                    )
                    continue
            stack.extend(reversed(node.named_children))
    return out


def _segments(path):
    path = re.sub(r"^[a-z]+://[^/]+", "", path or "")
    path = path.split("?", 1)[0].split("#", 1)[0]
    return tuple(
        "*" if _VARIABLE.match(part) else part
        for part in path.strip("/").split("/")
        if part
    )


def _sample(segments):
    """A concrete path a route answers, a filled-in part written ``x1``."""
    return "/" + "/".join("x1" if s == "*" else s for s in segments)


def _path_shaped(value):
    return value.startswith("/") and " " not in value and len(value) > 1


def _matches_path(entry, route):
    """Whether the written path ``entry`` names the route (segments
    ``route``): the same path, a prefix of it (``/api/`` or ``/api/*``),
    or a glob over it."""
    if not _path_shaped(entry):
        return False
    written = _segments(entry)
    if not written:
        return False
    if any(c in entry for c in "*?["):
        glob = "/" + "/".join(written)
        sample = _sample(route)
        if fnmatchcase(sample, glob) or fnmatchcase(sample, glob.rstrip("*") + "*"):
            return True
        if glob.endswith(("/**", "/*")):
            written = tuple(s for s in written if s.strip("*"))
    if len(written) > len(route):
        return False
    same = all(a == b or a == "*" or b == "*" for a, b in zip(route, written))
    if not same:
        return False
    return len(written) == len(route) or entry.endswith(("/", "*"))


def _compiled(pattern):
    try:
        return re.compile(pattern)
    except (re.error, RecursionError, OverflowError):
        return None


def _route_entry(value, is_pattern):
    """A test for a route's segments, if the entry may name routes."""
    if is_pattern:
        if "/" not in value:
            return None
        compiled = _compiled(value.replace(r"\/", "/"))
        if compiled is None:
            return None
        return lambda route: compiled.search(_sample(route)) is not None
    if not _path_shaped(value):
        return None
    return lambda route: _matches_path(value, route)


def listings(found, routes, variables, deployments=()):
    """The collections of ``found`` that list routes or environment
    variables: ``routes`` is [(target id, path)], ``variables`` {name:
    target id}, ``deployments`` [(file, [names])]. A collection lists
    routes when one entry or more names a route and at least half its
    entries are paths or patterns; it lists variables when two entries or
    more name one and at least half its entries do."""
    segmented = [(rid, _segments(path)) for rid, path in routes if path]
    out = []
    for collection in found:
        tests = [
            (value, _route_entry(value, is_pattern))
            for value, is_pattern in collection.entries
        ]
        shaped = [t for t in tests if t[1] is not None]
        size = len(collection.entries)
        if shaped and len(shaped) * 2 >= size:
            listed = []
            for value, test in shaped:
                listed.extend((rid, value) for rid, route in segmented if test(route))
            if listed:
                out.append(_listing(collection, "route", listed))
                continue
        named = [
            (variables[value], value)
            for value, _ in collection.entries
            if _NAME.match(value) and value in variables
        ]
        if len(named) >= 2 and len(named) * 2 >= size:
            out.append(_listing(collection, "environment", named))
    for file, names in deployments:
        named = [(variables[n], n) for n in names if n in variables]
        if len(named) >= 2:
            out.append(
                Listing(
                    file,
                    1,
                    0,
                    1,
                    "environment",
                    tuple(sorted(set(names)))[:_ENTRY_LIMIT],
                    tuple(sorted(set(named))),
                    "deployment",
                )
            )
    return out


def _listing(collection, kind, listed):
    return Listing(
        collection.file,
        collection.line,
        collection.column,
        collection.end_line,
        kind,
        tuple(value for value, _ in collection.entries),
        tuple(sorted(set(listed))),
    )


def shown(entries):
    """A listing's entries, as few as an answer shows."""
    return list(entries[:_SHOWN])
