"""Django: URLconf routes, and model column names from Django's own code."""

from deepthought.analysis.tools.service_contracts.contributions import (
    INDEXED_ROUTE_READERS,
)
from deepthought.core.plugins import Plugin

from .service_contracts import django_routes


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, django_routes)


PLUGIN = Plugin(
    name="django",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://docs.djangoproject.com/en/stable/topics/http/urls/",
        "https://docs.djangoproject.com/en/stable/ref/models/fields/#db-column",
    ),
    register=register,
)
