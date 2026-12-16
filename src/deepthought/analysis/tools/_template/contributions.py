"""What language and framework plugins contribute to the <tool> tool.

Name each point ``"<tool>.<what>"`` and document the interface a
contribution implements: what it is given, what it returns. A tool reads
its points here and never imports a plugin.
"""

from deepthought.core.plugins import plugin_registry

READERS = "_template.readers"


def readers():
    """``(languages, read)`` for each reader, in the order plugins loaded."""
    contributions = plugin_registry.contributions(READERS)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )
