"""Tornado: routes, read through the SCIP index."""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import tornado_routes


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, tornado_routes)


PLUGIN = Plugin(
    name="tornado",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://www.tornadoweb.org/en/stable/web.html#application-configuration",
        "https://www.tornadoweb.org/en/stable/routing.html",
    ),
    register=register,
)
