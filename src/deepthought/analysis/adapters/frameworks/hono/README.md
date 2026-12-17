# Hono

Hono route handlers are given the context as their first parameter and
send a JSON reply body with `c.json(body)`. The service-contracts tool
types the values sent there as the route's response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The context: `c.json(body, status?)` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Hono: Context, json()](https://hono.dev/docs/api/context#json)

## Known limits

- Only inline handlers (a function or arrow written as the route's
  handler argument) are read.
