# Koa

Handlers of koa-router routes are given Koa's context as their first
parameter and set the reply body with `ctx.body = body`. The
service-contracts tool types the values assigned there as the route's
response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The context: `ctx.body = body` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Koa: Response, response.body](https://koajs.com/#response)

## Known limits

- Only inline handlers are read.
