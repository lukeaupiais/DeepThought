"""Places that look like a contract link the readers did not make.

The readers of this tool link what they recognise: a route registered on a
router they know, a request sent by a client they know, a message sent on a
library they know. A link written through a convention no reader knows
leaves nothing behind, so the graph cannot say it is blind there. This pass
looks for the shapes such links leave in code, independently of the
readers, and keeps those no reader linked, so an answer can name them as
places to look:

- ``path``: a path-shaped string (``/api/items``) handed to a call, where
  no route or request was linked. Web routes and the requests that reach
  them are written this way in every language.
- ``shared_key``: the same name-shaped string handed first to method calls
  of two or more names in two or more files (``on("add")`` in one file,
  ``emit("add")`` in another), where nothing was linked. A message, an
  event or a stored value both sides name by the same text is written this
  way.
- ``environment_whole``: the whole process environment read at once
  (iterated, listed or copied), so the settings read from it are matched by
  code at run time and have no name the graph can link.

The shapes are syntax only, the same in Python, Go, TypeScript and
JavaScript; they carry no library, framework or project name.
"""

import re
from collections import defaultdict
from dataclasses import dataclass

from deepthought.core.tools.evidence import EvidenceRule, register_rule

from .folding import Folder, text
from .http import PLACEHOLDER

RULES = {
    "path": register_rule(
        EvidenceRule(
            "service-contracts.suspect-path",
            "pattern_matched",
            "A path-shaped string handed to a call no route or request reader "
            "linked: a place where a web link may exist that the graph does "
            "not hold.",
        )
    ),
    "shared_key": register_rule(
        EvidenceRule(
            "service-contracts.suspect-shared-key",
            "pattern_matched",
            "The same name-shaped string handed first to method calls of two "
            "or more names in two or more files, where nothing was linked: a "
            "message, event or stored value both sides may name by the same "
            "text.",
        )
    ),
    "environment_whole": register_rule(
        EvidenceRule(
            "service-contracts.suspect-environment-whole",
            "pattern_matched",
            "The whole process environment read at once (iterated, listed or "
            "copied): the settings read from it are matched at run time and "
            "have no name the graph can link.",
        )
    ),
}

_CALLS = {
    "python": "call",
    "go": "call_expression",
    "javascript": "call_expression",
    "typescript": "call_expression",
}
_STRINGS = {
    "python": ("string", "concatenated_string"),
    "go": ("interpreted_string_literal", "raw_string_literal"),
    "javascript": ("string", "template_string"),
    "typescript": ("string", "template_string"),
}
_MEMBERS = {
    "python": ("attribute", "attribute"),
    "go": ("selector_expression", "field"),
    "javascript": ("member_expression", "property"),
    "typescript": ("member_expression", "property"),
}
# One path segment: letters, digits and the characters routes use, or a
# part the code fills in.
_SEGMENT = r"[A-Za-z0-9_\-.~:{}@$" + PLACEHOLDER + r"]+"
# Segments joined by single slashes, so each text splits into segments one
# way only: a nested repeat (``(?:segment/?)+``) tries every split of a long
# segment before it fails, which takes exponential time on a text with a
# character no segment holds.
_PATH = re.compile(rf"^(?:https?://[^/\s]+)?/{_SEGMENT}(?:/{_SEGMENT})*/?$")
_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.:\-]{2,79}$")
_TEXT_LIMIT = 120


@dataclass(frozen=True)
class Suspect:
    file: str
    line: int
    column: int  # 0-based
    kind: str  # path | shared_key | environment_whole
    text: str


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    if arguments is None:
        return []
    return [
        a
        for a in arguments.named_children
        if a.type not in ("comment", "keyword_argument")
    ]


def _member_name(function, language, content):
    kind, field = _MEMBERS[language]
    if function is None or function.type != kind:
        return None
    name = function.child_by_field_name(field)
    return None if name is None else text(name, content)


def _value(folder, node, language):
    if node.type not in _STRINGS[language]:
        return None
    try:
        value = folder.evaluate(node)
    except Exception:  # noqa: BLE001 - a shape we cannot fold is no suspect
        return None
    return value if isinstance(value, str) else None


def _is_path(value):
    if not value or " " in value or value.strip("/" + PLACEHOLDER) == "":
        return False
    if not _PATH.match(value):
        return False
    # At least one segment that is written out, not only filled in.
    return any(
        re.search(r"[A-Za-z]", s) for s in value.split("/") if PLACEHOLDER not in s
    )


def _shown(value):
    return value.replace(PLACEHOLDER, "{}")[:_TEXT_LIMIT]


def _environment_whole(node, language, content):
    """Whether ``node`` reads the whole environment rather than one name."""
    written = text(node, content)
    parent = node.parent
    if language == "go":
        return (
            node.type == "call_expression"
            and text(node.child_by_field_name("function"), content) == "os.Environ"
        )
    if language == "python":
        if node.type != "attribute" or written != "os.environ" or parent is None:
            return False
        if parent.type == "attribute" and parent.child_by_field_name("object") == node:
            name = text(parent.child_by_field_name("attribute"), content)
            return name in ("items", "keys", "values", "copy")
        return parent.type in ("for_statement", "for_in_clause", "argument_list")
    if language in ("javascript", "typescript"):
        if node.type != "member_expression" or written != "process.env":
            return False
        if parent is None:
            return False
        if parent.type in ("arguments", "spread_element"):
            return True
        return (
            parent.type == "for_in_statement"
            and parent.child_by_field_name("right") == node
        )
    return False


def suspects(sources, linked):
    """The suspect places of ``sources`` ((language, file, content, tree)),
    leaving out each call that spans a line in ``linked`` (file to the set
    of lines where a route, request, message or setting was linked)."""
    found = []
    keys = defaultdict(list)  # key -> [(file, member, call node line, column)]
    for language, file, content, tree in sources:
        call_type = _CALLS.get(language)
        if call_type is None or tree is None:
            continue
        lines = linked.get(file, ())
        folder = None
        for node in _walk(tree.root_node):
            if _environment_whole(node, language, content):
                found.append(
                    Suspect(
                        file,
                        node.start_point.row + 1,
                        node.start_point.column,
                        "environment_whole",
                        text(node, content)[:_TEXT_LIMIT],
                    )
                )
                continue
            if node.type != call_type:
                continue
            start, end = node.start_point.row + 1, node.end_point.row + 1
            if any(start <= line <= end for line in lines):
                continue
            arguments = _arguments(node)
            if not arguments:
                continue
            if folder is None:
                folder = Folder(language, tree.root_node, content)
            for position, argument in enumerate(arguments):
                value = _value(folder, argument, language)
                if value is None:
                    continue
                if _is_path(value):
                    found.append(
                        Suspect(
                            file,
                            argument.start_point.row + 1,
                            argument.start_point.column,
                            "path",
                            _shown(value),
                        )
                    )
                    break
                if position == 0 and PLACEHOLDER not in value and _KEY.match(value):
                    member = _member_name(
                        node.child_by_field_name("function"), language, content
                    )
                    if member is not None:
                        keys[value].append(
                            (
                                file,
                                member,
                                argument.start_point.row + 1,
                                argument.start_point.column,
                            )
                        )
    for key, uses in keys.items():
        if len({f for f, _, _, _ in uses}) < 2 or len({m for _, m, _, _ in uses}) < 2:
            continue
        for file, _, line, column in uses:
            found.append(Suspect(file, line, column, "shared_key", key))
    return sorted(set(found), key=lambda s: (s.file, s.line, s.column, s.kind))
