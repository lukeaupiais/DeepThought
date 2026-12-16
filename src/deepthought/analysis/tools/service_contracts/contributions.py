"""What language and framework plugins contribute to the service-contracts
tool.

``INDEXED_ROUTE_READERS``: a function ``read(sources, indexed, definitions,
repository_id)`` that finds the routes a framework declares in code, using
the SCIP index to tell what each name is. ``sources`` holds only the files
in the plugin's languages. It returns ``(routes, unread)``: the ``Route``
facts found and an ``Unread`` for each declaration it could not read.
"""

from deepthought.core.plugins import plugin_registry

INDEXED_ROUTE_READERS = "service_contracts.indexed_route_readers"


def indexed_route_readers():
    """``(languages, read)`` for each indexed route reader, in the order the
    plugins loaded."""
    contributions = plugin_registry.contributions(INDEXED_ROUTE_READERS)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )
