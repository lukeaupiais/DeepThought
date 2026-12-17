"""Koa's context: a koa-router handler ``(ctx, next) => ...`` reads the
parsed request body as ``ctx.request.body`` and sets the reply body with
``ctx.body = body``."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
    ScriptRequestBody,
)

REPLIES = (ScriptReplyObject("koa-router", 0, property="body"),)

BODIES = (ScriptRequestBody("koa-router", 0, ("request", "body")),)
