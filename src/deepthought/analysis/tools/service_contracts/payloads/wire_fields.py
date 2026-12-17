"""The fields one side of a contract sends and the other side receives.

A route or message destination CARRIES a type on the side that serves it
and, where a client types the reply or the body it sends, on the client
side too. Both types are read from the same document, so the field written
under a name on one side is the field read under that name on the other:
the sender's field COPIES_FIELD into the receiver's.

The contracts tool marks each CARRIES edge with where in the document the
type sits (``wire_path``, the names of the fields followed from the
carried type) and the fields it sends under each name (``wire_names``,
``wire_lines``, ``wire_members``, declared in ``wire_file``), as the
language plugins read them (``WIRE_NAMES``). Fields are nodes another tool
writes, so the edges between them are made when tool outputs are combined.
"""

from __future__ import annotations

import bisect
import re

from collections import defaultdict

from deepthought.core.tools.contracts import RelationshipData
from deepthought.core.tools.evidence import EvidenceRule, register_rule

WIRE_FIELD_RULE = register_rule(
    EvidenceRule(
        "service-contracts.wire-field",
        "resolved",
        "The serving side and a client of the same route or message "
        "destination carry a type at the same place of the document (the "
        "same fields followed from the carried type, by the names they "
        "travel under); the field one side sends under a name is the field "
        "the other side receives under it. Each language plugin reads the "
        "name a field travels under from its declaration, as its serializer "
        "documents it, and says whether the reader matches names "
        "case-insensitively.",
    )
)


def members_for(
    readers, language, tree, content, line, sending, bases=None, resolve=None
):
    """(members, fold case) of the type named on ``line``, read by the
    first plugin of the language that reads members, with the members
    every plugin that declares more adds, and renamed by every plugin that
    renames them; None when no plugin reads the language. ``bases()``
    gives (tree, content, line, bases) of each declaration of the
    repository the type extends; ``resolve(node)`` the declarations a name
    of the type's file stands for (``WIRE_NAMES``)."""
    found, fold_case = None, False
    for languages, names in readers:
        if language not in languages or names.members is None or found is not None:
            continue
        found = names.members(tree, content, line, sending)
        fold_case = names.fold_case
    if found is None:
        return None
    for languages, names in readers:
        if language in languages and names.declare is not None:
            found = found + list(
                names.declare(
                    tree, content, line, sending, resolve or (lambda node: [])
                )
            )
    for languages, names in readers:
        if language in languages and names.rename is not None:
            found = names.rename(
                tree, content, line, found, sending, bases or (lambda: [])
            )
    return found, fold_case


def _reached(found, starts, contents, declarations, follow):
    """The mappers of ``found`` a function of ``starts`` names, and those
    a reached mapper ``follow(mapper)`` is true of names, transitively
    (see mapped_names)."""
    by_name = defaultdict(list)
    for mapper in found:
        by_name[mapper[1]].append(mapper)
    if not by_name:
        return []
    names = re.compile(
        rb"(?<![\w$])("
        + b"|".join(
            re.escape(n.encode()) for n in sorted(by_name, key=len, reverse=True)
        )
        + rb")(?![\w$])"
    )
    reached, queue, seen, breaks = [], list(starts), set(), {}
    while queue:
        span = queue.pop()
        if span in seen:
            continue
        seen.add(span)
        file, start, end = span
        content = contents.get(file)
        if content is None:
            continue
        for match in names.finditer(content, start, end):
            name = match.group(1).decode()
            if file not in breaks:
                breaks[file] = [m.end() for m in re.finditer(b"\n", content)]
            line = bisect.bisect_right(breaks[file], match.start()) + 1
            column = match.start() - (breaks[file][line - 2] if line > 1 else 0)
            targets = set(declarations(file, line, column, name) or ())
            for mapper in by_name[name]:
                if (mapper[0], mapper[2]) in targets:
                    reached.append(mapper)
                    if follow(mapper):
                        queue.append((mapper[0], mapper[3], mapper[4]))
    return reached


def sent_types(found, spans, contents, declarations):
    """{span: [(file, line)]}: the declarations of the types the mappers
    each function of ``spans`` ((file, start byte, end byte)) names write
    into a document (``body: ItemToJSON(item)``): what the function sends
    is that document. Only mappers that take a type of the repository and
    return none count (see mapped_names); one that only hands its
    parameter on to another (``return ItemToJSONTyped(value)``, typed or
    not) is followed to that one.

    ``found``, ``contents`` and ``declarations`` as for mapped_names."""
    found_by = {}
    for span in spans:
        for _, _, _, _, _, returns, takes, pairs in dict.fromkeys(
            _reached(found, [span], contents, declarations, lambda m: not m[7])
        ):
            if pairs and takes and not returns:
                found_by.setdefault(span, []).extend(sorted(takes))
    return found_by


def mapped_names(found, starts, contents, declarations):
    """{(file, line, sending): {member: name}}: the names the fields of a
    type travel under, by the functions that map a document to it or it to
    a document (``WIRE_NAMES`` ``mappers``), for the type declared on
    ``line`` of ``file``. A mapper counts where a function that makes a
    request (``starts``: (file, start byte, end byte)) names it, or a
    mapper that counts does (``items.map(ItemFromJSON)``): the document
    the request sends or receives is the one it maps, and a function of the
    same shape elsewhere (mapping a database row) is not read. One that
    returns the type from a document of no type of the repository reads it
    from the document's keys; one that takes the type and returns no type
    of the repository writes it under the properties of the object it
    returns (one mapping a type to another is neither). A field two
    mappers name differently keeps its own name.

    ``found``: [(file, name, line, start, end, returns, takes, pairs)];
    ``contents``: {file: bytes}; ``declarations(file, line, column,
    name)``: (file, line) of each declaration the name written there
    resolves to."""
    reached = _reached(found, starts, contents, declarations, lambda _: True)
    names_of = defaultdict(lambda: defaultdict(set))
    for _, _, _, _, _, returns, takes, pairs in dict.fromkeys(reached):
        for place in () if takes else returns:
            for written, read in pairs:
                names_of[(*place, False)][written].add(read)
        for place in () if returns else takes:
            for written, read in pairs:
                names_of[(*place, True)][read].add(written)
    return {
        key: {member: next(iter(n)) for member, n in members.items() if len(n) == 1}
        for key, members in names_of.items()
    }


def renamed(members, names):
    """``members`` with the names ``names`` ({member: name}) gives them."""
    return [
        (member, line, names.get(member, name) if name else name, *where)
        for member, line, name, *where in members
    ]


def edge_properties(file, members, path, fold_case):
    """The properties marking a CARRIES edge with the fields of its type;
    ``wire_files`` names the file of each field when one is declared in
    another file than the type."""
    named = [
        (name, line, member, (where or [None])[0] or file)
        for member, line, name, *where in members
        if name
    ]
    return {
        "wire_path": list(path),
        "wire_file": file,
        "wire_names": [n for n, _, _, _ in named],
        "wire_lines": [line for _, line, _, _ in named],
        "wire_members": [m for _, _, m, _ in named],
        **(
            {"wire_files": [f for _, _, _, f in named]}
            if any(f != file for _, _, _, f in named)
            else {}
        ),
        **({"wire_fold_case": True} if fold_case else {}),
    }


def bind_wire_fields(nodes, relationships, repo_url):
    """COPIES_FIELD edges from each field the sender of a document writes
    to the field the receiver reads under the same name: for a response the
    serving side sends and the client receives, for a request the other
    way round. Returns (relationships, counts)."""
    fields = defaultdict(list)
    for node in nodes:
        p = node.properties
        if "Field" in node.labels and p.get("file_path"):
            fields[(p["file_path"], p.get("start_line"))].append(
                (p.get("name") or "", p["qualified_name"])
            )

    def field_node(file, line, member):
        found = [
            qualified
            for name, qualified in fields.get((file, line), ())
            if name == member or name.endswith("." + member)
        ]
        return found[0] if len(found) == 1 else None

    groups = defaultdict(lambda: {"server": [], "client": []})
    unplaced = 0
    for rel in relationships:
        p = rel.properties
        if rel.type != "CARRIES" or "wire_path" not in p:
            continue
        members = []
        files = p.get("wire_files") or [p["wire_file"]] * len(p["wire_names"])
        for name, line, member, file in zip(
            p["wire_names"], p["wire_lines"], p["wire_members"], files, strict=True
        ):
            node = field_node(file, line, member)
            unplaced += node is None
            if node is not None:
                members.append((name, node))
        key = (
            rel.source_match["qualified_name"],
            p.get("direction"),
            p.get("body_key"),
            tuple(p["wire_path"]),
        )
        groups[key]["client" if p.get("side") == "client" else "server"].append(
            (members, bool(p.get("wire_fold_case")))
        )
    edges, seen = [], set()
    for (contract, direction, key, path), sides in groups.items():
        senders, receivers = (
            (sides["server"], sides["client"])
            if direction == "response"
            else (sides["client"], sides["server"])
        )
        for sent_members, _ in senders:
            sent, folded = defaultdict(list), defaultdict(list)
            for name, node in sent_members:
                sent[name].append((name, node))
                folded[name.lower()].append((name, node))
            for received, fold_case in receivers:
                for name, node in received:
                    found = sent.get(name) or (
                        folded.get(name.lower(), []) if fold_case else []
                    )
                    for written, source in found:
                        edge = (source, node, contract, direction, key)
                        if source == node or edge in seen:
                            continue
                        seen.add(edge)
                        edges.append(
                            RelationshipData(
                                "COPIES_FIELD",
                                ["Field", "Symbol"],
                                {"qualified_name": source, "repo_url": repo_url},
                                ["Field", "Symbol"],
                                {"qualified_name": node, "repo_url": repo_url},
                                {
                                    "contract": contract,
                                    "direction": direction,
                                    "wire": [*path, written],
                                    **({"body_key": key} if key else {}),
                                    "evidence_type": WIRE_FIELD_RULE.evidence_type,
                                    "rule_id": WIRE_FIELD_RULE.rule_id,
                                },
                            )
                        )
    return edges, {"fields_linked": len(edges), "fields_unplaced": unplaced}
