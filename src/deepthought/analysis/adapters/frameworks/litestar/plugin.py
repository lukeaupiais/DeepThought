"""Litestar: route handlers under the routers and apps that list them."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="litestar",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://docs.litestar.dev/latest/usage/routing/handlers.html",
        "https://docs.litestar.dev/latest/usage/routing/overview.html",
    ),
    register=register,
)
