"""Flask-AppBuilder: routes, read through the SCIP index."""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import appbuilder_routes


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, appbuilder_routes)


PLUGIN = Plugin(
    name="flask_appbuilder",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://flask-appbuilder.readthedocs.io/en/latest/views.html",
        "https://flask-appbuilder.readthedocs.io/en/latest/rest_api.html",
    ),
    register=register,
)
