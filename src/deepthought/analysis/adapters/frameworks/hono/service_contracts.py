"""Hono's context: a handler ``(c) => ...`` sends a JSON body with
``c.json(body, status?)``."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
)

REPLIES = (ScriptReplyObject("hono", 0, ("json",)),)
