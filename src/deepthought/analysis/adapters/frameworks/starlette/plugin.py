"""Starlette: routes under the Mounts and apps that hold them, and the
paths its URL builders give from a route's name."""

import re

from deepthought.analysis.tools.service_contracts.contributions import (
    PROJECT_ROUTE_READERS,
    URL_BUILDERS,
    UrlBuilder,
)
from deepthought.core.plugins import Plugin

from .service_contracts import prepare

# ``app.url_path_for(name, **params)``, ``request.url_for(name, **params)``
# and the same methods of routers and routes: FastAPI's classes inherit them.
_URL_BUILDER = UrlBuilder(
    re.compile(
        r"^scip-python python starlette \S+ `starlette\.[\w.]+`/\w+#"
        r"url_(?:path_)?for\(\)\.$"
    ),
    keyword="name",
)


def register(registry):
    registry.contribute(PROJECT_ROUTE_READERS, prepare)
    registry.contribute(URL_BUILDERS, _URL_BUILDER)


PLUGIN = Plugin(
    name="starlette",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://www.starlette.io/routing/",
        "https://www.starlette.io/routing/#reverse-url-lookups",
    ),
    register=register,
)
