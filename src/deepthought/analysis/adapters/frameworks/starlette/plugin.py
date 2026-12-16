"""Starlette: routes under the Mounts and apps that hold them."""

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)


PLUGIN = Plugin(
    name="starlette",
    kind="framework",
    languages=("python",),
    documentation=("https://www.starlette.io/routing/",),
    register=register,
)
