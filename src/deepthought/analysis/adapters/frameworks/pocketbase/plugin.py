"""PocketBase: the plugin manifest and what it registers.

Its router's routes, the bodies its handlers bind and write, and the
requests its JavaScript SDK sends, for the service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    GO_HANDLER_BODIES,
    GO_ROUTERS,
    SCRIPT_CLIENT_METHODS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import HANDLER_BODIES, ROUTES, SDK_SEND


def register(registry):
    registry.contribute(GO_ROUTERS, ROUTES)
    registry.contribute(GO_HANDLER_BODIES, HANDLER_BODIES)
    registry.contribute(SCRIPT_CLIENT_METHODS, SDK_SEND)


PLUGIN = Plugin(
    name="pocketbase",
    kind="framework",
    languages=("go", "typescript", "javascript"),
    documentation=(
        "https://pocketbase.io/docs/go-routing/",
        "https://pocketbase.io/docs/js-routing/",
        "https://github.com/pocketbase/js-sdk#send",
    ),
    register=register,
)
