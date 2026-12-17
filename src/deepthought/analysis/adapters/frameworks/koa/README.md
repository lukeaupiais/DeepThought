# Koa

Handlers of koa-router routes are given Koa's context as their first
parameter, read the body a body parser put at `ctx.request.body` and set
the reply body with `ctx.body = body`. The service-contracts tool types the
body read as the route's request and the values assigned as its response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The context: `ctx.body = body`; the request body: `ctx.request.body` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Koa: Response, response.body](https://koajs.com/#response)

## Known limits

- A handler declared elsewhere is read only where the SCIP index resolves
  the route's handler name to its declaration.
