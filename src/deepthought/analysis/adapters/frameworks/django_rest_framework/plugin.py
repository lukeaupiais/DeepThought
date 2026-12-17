"""Django REST framework: the plugin manifest and what it registers.

It gives the service-contracts tool the serializer each view reads its
request into and replies with. Its router and view reading
(``routers.py``) is used by the Django plugin's URLconf reader.
"""

from deepthought.analysis.tools.service_contracts.contributions import (
    FIELD_TYPES,
    ROUTE_PAYLOADS,
    WIRE_NAMES,
)
from deepthought.core.plugins import Plugin

from .service_contracts import PAYLOADS, nested_fields
from .wire import WIRE_NAMES as SERIALIZER_FIELDS


def register(registry):
    for payloads in PAYLOADS:
        registry.contribute(ROUTE_PAYLOADS, payloads)
    registry.contribute(WIRE_NAMES, SERIALIZER_FIELDS)
    registry.contribute(FIELD_TYPES, nested_fields)


PLUGIN = Plugin(
    name="django_rest_framework",
    kind="framework",
    languages=("python",),
    documentation=(
        "https://www.django-rest-framework.org/api-guide/generic-views/",
        "https://www.django-rest-framework.org/api-guide/viewsets/",
        "https://www.django-rest-framework.org/api-guide/pagination/",
        "https://www.django-rest-framework.org/api-guide/routers/",
    ),
    register=register,
)
