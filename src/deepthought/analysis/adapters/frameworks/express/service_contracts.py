"""Express's reply object: a handler ``(req, res, next)`` sends its body with
``res.json(body)``, ``res.jsonp(body)`` or ``res.send(body)``, also after
``res.status(code)`` (each returns the response)."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
)

REPLIES = (
    ScriptReplyObject("express", 1, ("json", "jsonp", "send")),
    # A route chain: router.route("/x").get(handler).
    ScriptReplyObject("express-route", 1, ("json", "jsonp", "send")),
)
