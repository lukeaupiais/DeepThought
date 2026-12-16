"""What framework plugins contribute to the data-contracts tool.

``data_contracts.name_text_families``: a library input that takes the name
of stored data as text, as a ``name_texts.Family``. ``positions(symbols)``
gives the argument positions that take a table name at a call the index
resolves to ``symbols``; ``chain(language, content, call, file=,
resolve=)`` gives what the code does with the named table there
(``READS``, ``WRITES``); ``markers`` are byte strings one of which a source
file holds when it can use the library (the tool reads no names when no
file does). The tool follows each text through the project's own helpers
(``name_texts``) and links the caller to the table it names.
"""

from deepthought.core.plugins import plugin_registry

NAME_TEXT_FAMILIES = "data_contracts.name_text_families"


def name_text_families():
    """The Families plugins contributed, in the order plugins loaded."""
    return tuple(c.value for c in plugin_registry.contributions(NAME_TEXT_FAMILIES))
