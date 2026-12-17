"""The request body and reply types of FastAPI routes, as the route's
parameters and its ``response_model`` or return annotation name them
(``python_payloads.route_payloads``)."""

import re

from deepthought.analysis.tools.service_contracts.contributions import RoutePayloads
from deepthought.analysis.tools.service_contracts.payloads import python_payloads
from deepthought.core.tools.evidence import EvidenceRule, register_rule

RULES = {
    "request": register_rule(
        EvidenceRule(
            "service-contracts.fastapi-body-type",
            "resolved",
            "A FastAPI path operation reads its request body as this type: "
            "the annotation of a handler parameter marked Body, Form or File "
            "of fastapi, or unmarked, not in the path and naming a pydantic, "
            "SQLModel or dataclass model; a scip-python index resolves each "
            "name, marker and base.",
        )
    ),
    "response": register_rule(
        EvidenceRule(
            "service-contracts.fastapi-response-type",
            "resolved",
            "A FastAPI path operation writes its response as this type: its "
            "decorator's response_model, else the handler's return "
            "annotation; a scip-python index resolves each name.",
        )
    ),
}


def _payloads(references, trees, route, definitions):
    found, unresolved = python_payloads.route_payloads(
        references,
        trees,
        route.file,
        route.payloads,
        set(re.findall(r"\{(\w+)(?::\w+)?\}", route.path)),
    )
    return [(*entry, None) for entry in found], unresolved


PAYLOADS = RoutePayloads("fastapi", _payloads, RULES)
