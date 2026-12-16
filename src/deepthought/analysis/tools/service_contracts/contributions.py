"""What language and framework plugins contribute to the service-contracts
tool.

``INDEXED_ROUTE_READERS``: a function ``read(sources, indexed, definitions,
repository_id)`` that finds the routes a framework declares in code, using
the SCIP index to tell what each name is. ``sources`` holds only the files
in the plugin's languages. It returns ``(routes, unread)``: the ``Route``
facts found and an ``Unread`` for each declaration it could not read.

``FILE_ROUTE_READERS``: a function ``read(tree, content, repository_id,
file, definitions)`` that finds the routes one source file declares, from
its syntax tree alone. It is called for each file in the plugin's
languages and returns ``(routes, unread)`` as above.

``PROJECT_ROUTE_READERS``: for routes whose path depends on other files
(a router mounted elsewhere, a project's routes directory), a function
``prepare(root, sources)`` that scans the repository at ``root`` and the
sources in the plugin's languages (``(coverage, content, tree)``) and
returns ``None`` when the project does not use the framework, else a
function ``read(tree, content, repository_id, file, definitions)`` called
for each non-test file in those languages, returning ``(routes,
unread)``.
"""

from deepthought.core.plugins import plugin_registry

INDEXED_ROUTE_READERS = "service_contracts.indexed_route_readers"
FILE_ROUTE_READERS = "service_contracts.file_route_readers"
PROJECT_ROUTE_READERS = "service_contracts.project_route_readers"


def _readers(point):
    """``(languages, read)`` for each reader at ``point``, in the order the
    plugins loaded."""
    contributions = plugin_registry.contributions(point)
    return tuple(
        (plugin_registry.plugins[c.plugin].languages, c.value) for c in contributions
    )


def indexed_route_readers():
    return _readers(INDEXED_ROUTE_READERS)


def file_route_readers():
    return _readers(FILE_ROUTE_READERS)


def project_route_readers():
    return _readers(PROJECT_ROUTE_READERS)
