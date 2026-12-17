"""Koa: the plugin manifest and what it registers.

The context its handlers read the request body from and set their reply
body on, for the service-contracts tool.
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
    name="koa",
    kind="framework",
    languages=("typescript", "javascript"),
    documentation=("https://koajs.com/#response",),
    register=register,
)
