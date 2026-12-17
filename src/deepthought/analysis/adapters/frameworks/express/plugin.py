"""Express: the plugin manifest and what it registers.

The request body its handlers read and the reply object they send their
body through, for the service-contracts tool.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    SCRIPT_REPLY_OBJECTS,
    SCRIPT_REQUEST_BODIES,
)
from deepthought.core.plugins import Plugin

from .service_contracts import BODIES, REPLIES


def register(registry):
    for reply in REPLIES:
        registry.contribute(SCRIPT_REPLY_OBJECTS, reply)
    for body in BODIES:
        registry.contribute(SCRIPT_REQUEST_BODIES, body)


PLUGIN = Plugin(
    name="express",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=("https://expressjs.com/en/api.html#res",),
    register=register,
)
