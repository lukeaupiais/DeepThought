# Hono

Hono route handlers are given the context as their first parameter, read
the JSON body their validator checked with `c.req.valid("json")` and send a
JSON reply body with `c.json(body)`. The service-contracts tool types the
body read as the route's request and the values sent as its response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The context: `c.json(body, status?)`; the request body: `c.req.valid("json")` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Hono: Context, json()](https://hono.dev/docs/api/context#json)
- [Hono: Validation](https://hono.dev/docs/guides/validation)

## Known limits

- A handler declared elsewhere is read only where the SCIP index resolves
  the route's handler name to its declaration.
