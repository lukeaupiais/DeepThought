"""PocketBase for the service-contracts tool: the routes an application
registers on its router, the bodies its handlers bind and write, and the
requests its JavaScript SDK sends.

- Routes: ``tools/router``'s ``Router`` and ``RouterGroup``, known by the
  type the Go type checker gives a call's receiver. The verbs ``GET`` ...
  ``OPTIONS(path, action)``, ``Any(path, action)`` and ``Route(method,
  path, action)`` register a route; ``Group(prefix)`` returns a group under
  the prefix, and ``Bind``/``BindFunc``/``Unbind`` the same group.
- Handler bodies: the router ``Event``'s ``BindBody(dst)`` reads the
  request body and ``JSON(status, data)`` writes the reply. Handlers are
  given a ``core.RequestEvent``, which embeds the router ``Event``; the
  tool matches the promoted methods by their declaring package.
- SDK requests: ``send(path, options)`` where the SCIP index resolves the
  called name to the SDK's ``Client#send()``, with the options' method
  (GET without one).

The library is published under two module paths (github.com and
ganigeorgiev.com); both are read.
"""

import re

from deepthought.analysis.tools.service_contracts.contributions import (
    GoHandlerBodies,
    GoRouter,
    ScriptClientMethod,
)
from deepthought.analysis.tools.service_contracts.routes.go_routes import RouterModel
from deepthought.core.tools.evidence import EvidenceRule, register_rule

MODULES = (
    "github.com/pocketbase/pocketbase",
    "ganigeorgiev.com/pocketbase/pocketbase",
)
ROUTER_PACKAGES = tuple(f"{module}/tools/router" for module in MODULES)

ROUTES = GoRouter(
    packages=ROUTER_PACKAGES,
    model=RouterModel(
        "pocketbase",
        {m: m for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")},
        {"Any": (0, 1)},
        {"Route": (1, 2)},
        0,  # the action is the argument after the path
        frozenset({"Group"}),
        frozenset({"Bind", "BindFunc", "Unbind"}),
        types=frozenset({"Router", "RouterGroup"}),
        roots=frozenset({"Router"}),
    ),
    rule=register_rule(
        EvidenceRule(
            "service-contracts.pocketbase-route",
            "pattern_matched",
            "A GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS call (path, action), an "
            "Any call (path, action) or a Route call (method, path, action) on "
            "a PocketBase Router or RouterGroup (tools/router) declares this "
            "path; Group joins its prefix and Bind/BindFunc/Unbind keep it. "
            "The Go type checker types the receiver as the library's router, "
            "so the router is known by its type, not its name.",
        )
    ),
)

HANDLER_BODIES = GoHandlerBodies(
    calls={
        **{(p, "Event", "BindBody"): ("request", 0) for p in ROUTER_PACKAGES},
        **{(p, "Event", "JSON"): ("response", 1) for p in ROUTER_PACKAGES},
    },
    imports=tuple(f"{module}/" for module in MODULES),
)

SDK_SEND = ScriptClientMethod(
    re.compile(r"^scip-typescript npm pocketbase \S+ \S*Client#send\(\)\.$"),
    "pocketbase",
)
