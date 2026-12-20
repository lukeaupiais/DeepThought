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

``TEMPLATE_READS``: a function ``read(root, result, fields,
packages_directory=None)`` giving the
template files the repository's code runs and what they read, as the
plugin's language and template engine decide them: ``(reads, runs,
unbound)``. ``reads`` are objects with ``file``, ``line`` and ``column``
(0-based) of the read in the template file, ``kind`` ("Field": ``target`` is
the id of one of ``fields``, the SCIP field definitions; "Method": the id of
a definition of ``result``) and ``target``; ``runs`` have ``caller`` (a
function or method definition id of ``result``), the ``line`` and
``column`` of the call running the template, and the template ``file``;
both carry the ``rule`` (an EvidenceRule) their edge is marked with.
``unbound`` counts the reads and runs the plugin found but could not tie to
one declaration of the graph. The tool adds a File node for each template
file no language tool reads, a READS_FIELD (field) or CALLS (method) edge
for each read and a CALLS edge from each caller to the template file.
``packages_directory``, when the run installs the workspace's packages, is
the directory the indexers installed them into (``prepare_once`` of the
language plugin reads it).

``FILE_NAMES``: a function ``names(tree)`` giving the file names the
syntax tree of a source file writes out, as ``(kind, text, line, column)``
(line 1-based, column 0-based): kind ``"path"`` for a string literal
written in full (no interpolation), ``"pattern"`` for a glob pattern the
language packs the matching files into the build with, placed on the
declaration that holds them. The tool links each to the repository files
it names (``file_names.resolve``).
"""

from deepthought.core.plugins import plugin_registry

UNNAMED_FIELD_WRITES = "tree_sitter.unnamed_field_writes"


def unnamed_field_writes():
    """``(languages, scan)`` for each scanner, in the order plugins loaded."""
    contributions = plugin_registry.contributions(UNNAMED_FIELD_WRITES)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )


TEMPLATE_READS = "tree_sitter.template_reads"


def template_reads():
    """The template readers, in the order plugins loaded."""
    return tuple(c.value for c in plugin_registry.contributions(TEMPLATE_READS))


FILE_NAMES = "tree_sitter.file_names"


def file_names():
    """``(languages, names)`` for each reader, in the order plugins loaded."""
    contributions = plugin_registry.contributions(FILE_NAMES)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )
