"""Express's request and reply objects: a handler ``(req, res, next)``
reads the parsed request body as ``req.body`` and sends its reply body with
``res.json(body)``, ``res.jsonp(body)`` or ``res.send(body)``, also after
``res.status(code)`` (each returns the response)."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
    ScriptRequestBody,
)

REPLIES = (
    ScriptReplyObject("express", 1, ("json", "jsonp", "send")),
    # A route chain: router.route("/x").get(handler).
    ScriptReplyObject("express-route", 1, ("json", "jsonp", "send")),
)

BODIES = (
    ScriptRequestBody("express", 0, ("body",)),
    ScriptRequestBody("express-route", 0, ("body",)),
)
