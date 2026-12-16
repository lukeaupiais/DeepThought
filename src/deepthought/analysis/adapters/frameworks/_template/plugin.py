"""<Framework>: the plugin manifest and what it registers.

To add a framework, copy this folder to ``frameworks/<framework>/`` (the
package name, lower case with underscores), then:

1. Fill in ``PLUGIN``: the name, the languages it reads, and the official
   documentation the behaviour follows.
2. Put each reader in the module named after the tool it feeds
   (``service_contracts.py``, ``data_contracts.py``, ...). Delete the
   modules you do not need.
3. Register each reader in ``register`` at the point the tool declares in
   its ``contributions.py``.
4. Write the README and the tests (``tests/test_<framework>_*.py``).

The engine finds the plugin by this module; nothing else imports it. Keep
everything specific to the framework in this folder, and everything that
is not in a tool, ``core`` or ``common``. Never import another plugin.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import routes


def register(registry):
    """Hand this plugin's readers to the tools, one ``contribute`` call per
    reader, at the point the tool names in its ``contributions.py``."""
    registry.contribute(INDEXED_ROUTE_READERS, routes)


PLUGIN = Plugin(
    name="_template",
    kind="framework",
    languages=("python",),
    documentation=("https://example.org/framework/documentation",),
    register=register,
)
