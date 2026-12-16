"""Falcon: routes, read through the SCIP index."""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import falcon_routes


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, falcon_routes)


PLUGIN = Plugin(
    name="falcon",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://falcon.readthedocs.io/en/stable/api/app.html#falcon.App.add_route",
        "https://falcon.readthedocs.io/en/stable/api/routing.html",
    ),
    register=register,
)
