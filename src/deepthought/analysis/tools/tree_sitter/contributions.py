"""What language plugins contribute to the tree-sitter tool.

``UNNAMED_FIELD_WRITES``: a function ``scan(file, tree, types, fields)``
that adds to ``types`` the names of the types whose fields the source
``file`` writes without naming them, and to ``fields`` the names of the
fields it lets other code write without naming them (an address or
reference taken of the field) and of those code outside the repository
can write (public fields of a package other projects may import). A
``*`` in ``types`` stands for every type: the file writes fields it does
not name at all. The tool calls it on the syntax tree of each source file in
the plugin's languages. A field of those languages outside both sets has
every write named in the index, and the tool marks it ``writes_complete``;
a field of a language with no such function is never marked.
"""

from deepthought.core.plugins import plugin_registry

UNNAMED_FIELD_WRITES = "tree_sitter.unnamed_field_writes"


def unnamed_field_writes():
    """``(languages, scan)`` for each scanner, in the order plugins loaded."""
    contributions = plugin_registry.contributions(UNNAMED_FIELD_WRITES)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )
