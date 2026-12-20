"""Django: URLconf routes, the paths ``reverse`` gives from a route's name,
its test client's requests, and model column names from Django's own code."""

import re

from deepthought.analysis.tools.service_contracts.contributions import (
    CLIENT_METHODS,
    INDEXED_ROUTE_READERS,
    URL_BUILDERS,
    ClientMethod,
    UrlBuilder,
)
from deepthought.core.plugins import Plugin

from .service_contracts import django_routes

# ``reverse(viewname, ...)`` and ``reverse_lazy(viewname, ...)``.
_REVERSE = UrlBuilder(
    re.compile(
        r"^scip-python python [Dd]jango \S+ `django\.urls\.base`/"
        r"reverse(?:_lazy)?(?:\(\))?\.$"
    ),
    keyword="viewname",
)

# The test client, which sends its requests through the URLconf
# (``self.client.get(path)``).
_TEST_CLIENT = ClientMethod(
    re.compile(
        r"^scip-python python [Dd]jango \S+ `django\.test\.client`/"
        r"(?:Async)?Client#(?:get|post|put|patch|delete|head|options|trace)"
        r"\(\)\.$"
    ),
    "django-test-client",
)


def register(registry):
    registry.contribute(INDEXED_ROUTE_READERS, django_routes)
    registry.contribute(URL_BUILDERS, _REVERSE)
    registry.contribute(CLIENT_METHODS, _TEST_CLIENT)


PLUGIN = Plugin(
    name="django",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://docs.djangoproject.com/en/stable/topics/http/urls/",
        "https://docs.djangoproject.com/en/stable/ref/urlresolvers/#reverse",
        "https://docs.djangoproject.com/en/stable/topics/testing/tools/#the-test-client",
        "https://docs.djangoproject.com/en/stable/ref/models/fields/#db-column",
    ),
    register=register,
)
