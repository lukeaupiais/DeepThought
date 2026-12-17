"""The members of types generated from protobuf messages, bound to the
message fields they are generated from.

The contracts tool marks each GENERATED_FROM edge from a generated type to
its message with the members the type's language plugin reads
(``WIRE_NAMES`` members: the member, its line and the name it travels
under) that name a field of the message (``generated_members``). The
member nodes come from other tools (the index's fields), so the edges from
each member to its ``ProtoField`` are bound once every tool's nodes are in
(``bind_generated_fields``), the way wire fields are.
"""

from __future__ import annotations

from collections import defaultdict

from deepthought.core.tools.contracts import RelationshipData
from deepthought.core.tools.evidence import EvidenceRule, register_rule

GENERATED_FIELD_RULE = register_rule(
    EvidenceRule(
        "service-contracts.generated-proto-field",
        "resolved",
        "A member of a type generated from a protobuf message (GENERATED_FROM "
        "it) is generated from the message's field its generator names it "
        "after: protoc-gen-js's getX/setX accessors in the module's .d.ts (X the "
        "field name in upper camel case, List or Map after a repeated or map "
        "field); for a type a language plugin reads members of, the member "
        "whose wire name (protoc-gen-go's json struct tag, protobuf-es's and "
        "ts-proto's property) is the field's name or its JSON name, which "
        "protoc keeps unique within a message.",
    )
)


def generated_members(members, fields):
    """{"field_members", "field_lines", "field_names"}: the members of a
    generated type that name a field of its message. ``members``: [(member,
    line, wire name, ...)] as a ``WIRE_NAMES`` members reader gives them;
    ``fields``: the message's fields (``name``, ``json_name``). A member
    matching no field, or a field two members match, is left out."""
    by_name = {}
    for field in fields:
        by_name[field.name] = field.name
        if field.json_name:
            by_name.setdefault(field.json_name, field.name)
    found = defaultdict(list)
    for member, line, name, *_ in members:
        if member is None or name is None or name not in by_name:
            continue
        found[by_name[name]].append((member, line))
    chosen = sorted(
        (owners[0][0], owners[0][1], field)
        for field, owners in found.items()
        if len(owners) == 1
    )
    if not chosen:
        return {}
    return {
        "field_members": [member for member, _, _ in chosen],
        "field_lines": [line for _, line, _ in chosen],
        "field_names": [field for _, _, field in chosen],
    }


def bind_generated_fields(nodes, relationships, repo_url):
    """GENERATED_FROM edges from each member a GENERATED_FROM edge of its
    type lists (``generated_members``) to the message's ProtoField: the
    member is the Field node another tool declares at that line of the
    type's file under that name. Returns (relationships, counts)."""
    members = defaultdict(list)
    for node in nodes:
        p = node.properties
        if "Field" in node.labels and p.get("file_path") and p.get("name"):
            members[(p["file_path"], p.get("start_line"))].append(
                (p["name"], node.labels, p["qualified_name"])
            )
    edges, seen, unplaced = [], set(), 0
    for rel in relationships:
        p = rel.properties
        if rel.type != "GENERATED_FROM" or "field_members" not in p:
            continue
        message = rel.target_match["qualified_name"]
        for member, line, field in zip(
            p["field_members"], p["field_lines"], p["field_names"], strict=True
        ):
            found = [
                (labels, qualified)
                for name, labels, qualified in members.get((p["file_path"], line), ())
                if name == member or name.endswith("." + member)
            ]
            if len(found) != 1:
                unplaced += 1
                continue
            labels, qualified = found[0]
            target = f"{message}::field::{field}"
            if (qualified, target) in seen:
                continue
            seen.add((qualified, target))
            edges.append(
                RelationshipData(
                    "GENERATED_FROM",
                    list(labels),
                    {"qualified_name": qualified, "repo_url": repo_url},
                    ["ProtoField"],
                    {"qualified_name": target, "repo_url": repo_url},
                    {
                        "evidence_type": GENERATED_FIELD_RULE.evidence_type,
                        "rule_id": GENERATED_FIELD_RULE.rule_id,
                    },
                )
            )
    return edges, {"generated_fields_linked": len(edges), "unplaced": unplaced}
