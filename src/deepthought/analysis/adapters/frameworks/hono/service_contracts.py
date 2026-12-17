"""Hono's context: a handler ``(c) => ...`` reads the request body its
validator checked with ``c.req.valid("json")`` and sends a JSON body with
``c.json(body, status?)``."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
    ScriptRequestBody,
)

REPLIES = (ScriptReplyObject("hono", 0, ("json",)),)

BODIES = (ScriptRequestBody("hono", 0, ("req", "valid"), "json"),)
