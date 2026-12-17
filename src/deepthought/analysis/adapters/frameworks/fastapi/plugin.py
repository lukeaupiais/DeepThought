"""FastAPI: the plugin manifest and what it registers.

It gives the service-contracts tool the types each route reads its
request body into and replies with.
"""

from deepthought.analysis.tools.service_contracts.contributions import ROUTE_PAYLOADS
from deepthought.core.plugins import Plugin

from .service_contracts import PAYLOADS


def register(registry):
    registry.contribute(ROUTE_PAYLOADS, PAYLOADS)


PLUGIN = Plugin(
    name="fastapi",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://fastapi.tiangolo.com/tutorial/body/",
        "https://fastapi.tiangolo.com/tutorial/response-model/",
        "https://fastapi.tiangolo.com/tutorial/dependencies/",
    ),
    register=register,
)
