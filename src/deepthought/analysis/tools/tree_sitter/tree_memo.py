"""Answers about a parsed syntax tree worked out once per tree.

Readers that look a declaration up by the line its name is on, or list a
file's declarations, ask the same tree again for every type a document
carries; each answer otherwise walks the whole tree. A tree cannot be
weakly referenced, so the answers (and the tree) are held until
``forget()``, which the tool that holds the trees calls when it is done.
"""

_MEMO = {}


def per_tree(tree, key, compute):
    """``compute()``, the first time ``key`` is asked of ``tree`` (or of the
    bytes a tree was parsed from); the same value after that, until
    ``forget()``."""
    entry = _MEMO.get(id(tree))
    if entry is None or entry[0] is not tree:
        entry = _MEMO[id(tree)] = (tree, {})
    answers = entry[1]
    if key not in answers:
        answers[key] = compute()
    return answers[key]


def declaration_on_row(tree, kinds, row):
    """The first node of ``kinds`` (a tuple of node types) whose ``name``
    field starts on ``row`` (0-based), in the order a walk from the root
    over named children meets them (parents first, then source order), or
    None."""

    def rows():
        found = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in kinds:
                name = node.child_by_field_name("name")
                if name is not None:
                    found.setdefault(name.start_point[0], node)
            stack.extend(reversed(node.named_children))
        return found

    return per_tree(tree, ("declaration_on_row", kinds), rows).get(row)


def forget():
    """Drop every answer and the trees they were asked of."""
    _MEMO.clear()
