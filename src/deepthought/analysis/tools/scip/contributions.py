"""What language plugins contribute to the SCIP tool.

``INDEX_PASSES``: an ``IndexPass`` that corrects an index after its
indexer runs, with the language's own compiler. ``run(index, directory,
prefix, timeout)`` changes the parsed SCIP ``index`` in place: the
indexer ran in ``directory`` and the index's document paths are under
``prefix`` ("" for none). It returns the counts kept in the index's
receipt (a ``status`` and ``reason`` when it could not run; the index is
then kept as the indexer wrote it). ``indexer`` names the indexer whose
indexes it corrects. Raise ``version`` when what the pass changes
changes: an index kept from an older version is made again.
``share(files)``, when given, is a context manager the indexer's runs over
parts of ``files`` (``indexers._index_in_parts``) run inside: the pass may
do once there what each part would otherwise do again.
"""

from collections.abc import Callable
from dataclasses import dataclass

from deepthought.core.plugins import plugin_registry

INDEX_PASSES = "scip.index_passes"


@dataclass(frozen=True)
class IndexPass:
    name: str
    indexer: str
    run: Callable
    version: int
    share: Callable | None = None


def index_passes(indexer):
    """The passes contributed for ``indexer``, in the order the plugins
    loaded."""
    return tuple(
        c.value
        for c in plugin_registry.contributions(INDEX_PASSES)
        if c.value.indexer == indexer
    )
