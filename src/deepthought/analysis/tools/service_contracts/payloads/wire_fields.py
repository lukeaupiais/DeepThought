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
