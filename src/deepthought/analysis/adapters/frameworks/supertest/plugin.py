"""SuperTest: requests a test sends to an app or server
(``request(app).get("/users")``), which reach the route of that path."""

import re

from deepthought.analysis.tools.service_contracts.contributions import (
    CLIENT_METHODS,
    ClientMethod,
)
from deepthought.core.plugins import Plugin

# The request methods of SuperTest's agent (types 6 and later declare them
# on ``TestAgent``), and the ``supertest`` function they are called on
# (earlier types take them from superagent, often not installed).
_TEST_CLIENT = ClientMethod(
    re.compile(
        r"^scip-typescript npm @types/supertest \S+ \S+/TestAgent#"
        r"(?:get|post|put|patch|delete|head|options)\(\)\.$"
    ),
    "supertest",
    factory=re.compile(
        r"^scip-typescript npm @types/supertest \S+ `index\.d\.ts`/supertest(?:\(\))?\.$"
    ),
)


def register(registry):
    registry.contribute(CLIENT_METHODS, _TEST_CLIENT)


PLUGIN = Plugin(
    name="supertest",
    kind="framework",
    languages=("javascript", "typescript"),
    documentation=("https://github.com/ladjs/supertest#readme",),
    register=register,
)
