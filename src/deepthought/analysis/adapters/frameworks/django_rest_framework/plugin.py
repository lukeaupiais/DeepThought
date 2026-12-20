"""Django REST framework: the plugin manifest and what it registers.

It gives the service-contracts tool the serializer each view reads its
request into and replies with. Its router and view reading
(``routers.py``) is used by the Django plugin's URLconf reader.
"""

import re

from deepthought.analysis.tools.service_contracts.contributions import (
    CLIENT_METHODS,
    FIELD_TYPES,
    ROUTE_PAYLOADS,
    WIRE_NAMES,
    ClientMethod,
)
from deepthought.core.plugins import Plugin

from .service_contracts import PAYLOADS, nested_fields
from .wire import WIRE_NAMES as SERIALIZER_FIELDS

# The test client (``self.client.get(path)`` in an ``APITestCase``).
_TEST_CLIENT = ClientMethod(
    re.compile(
        r"^scip-python python djangorestframework \S+ `rest_framework\.test`/"
        r"APIClient#(?:get|post|put|patch|delete|head|options)\(\)\.$"
    ),
    "django-rest-framework-test-client",
)


def register(registry):
    for payloads in PAYLOADS:
        registry.contribute(ROUTE_PAYLOADS, payloads)
    registry.contribute(WIRE_NAMES, SERIALIZER_FIELDS)
    registry.contribute(FIELD_TYPES, nested_fields)
    registry.contribute(CLIENT_METHODS, _TEST_CLIENT)


PLUGIN = Plugin(
    name="django_rest_framework",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://www.django-rest-framework.org/api-guide/generic-views/",
        "https://www.django-rest-framework.org/api-guide/viewsets/",
        "https://www.django-rest-framework.org/api-guide/pagination/",
        "https://www.django-rest-framework.org/api-guide/routers/",
        "https://www.django-rest-framework.org/api-guide/testing/#apiclient",
    ),
    register=register,
)
