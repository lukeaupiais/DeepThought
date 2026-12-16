"""Flask: routes registered in code, and Flask-RESTful/RESTX resources."""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import flask_view_routes


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, flask_view_routes)


PLUGIN = Plugin(
    name="flask",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://flask.palletsprojects.com/en/stable/api/#flask.Flask.add_url_rule",
        "https://flask.palletsprojects.com/en/stable/views/",
        "https://flask-restx.readthedocs.io/en/latest/quickstart.html",
    ),
    register=register,
)
