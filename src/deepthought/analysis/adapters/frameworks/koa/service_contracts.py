"""Koa's context: a koa-router handler ``(ctx, next) => ...`` sets the
reply body with ``ctx.body = body``."""

from deepthought.analysis.tools.service_contracts.contributions import (
    ScriptReplyObject,
)

REPLIES = (ScriptReplyObject("koa-router", 0, property="body"),)
