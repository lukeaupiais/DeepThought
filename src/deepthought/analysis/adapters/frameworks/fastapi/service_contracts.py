"""The request body and reply types of FastAPI routes, as the route's
parameters and its ``response_model`` or return annotation name them
(``python_payloads.route_payloads``)."""

import re

from deepthought.analysis.tools.service_contracts.contributions import RoutePayloads
from deepthought.analysis.tools.service_contracts.payloads import python_payloads


def _payloads(references, trees, route, definitions):
    return python_payloads.route_payloads(
        references,
        trees,
        route.file,
        route.payloads,
        set(re.findall(r"\{(\w+)(?::\w+)?\}", route.path)),
    )


PAYLOADS = RoutePayloads("fastapi", _payloads)
