# Express

Express route handlers are given the response object as their second
parameter and send the reply body through it. The service-contracts tool
types the values sent there as the route's response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The reply object: `res.json(body)`, `res.jsonp(body)`, `res.send(body)`, also after `res.status(code)` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Express API: res](https://expressjs.com/en/api.html#res)

## Known limits

- Only inline handlers (a function or arrow written as the route's
  handler argument) are read; a handler declared elsewhere is not.
- `res.send` of a string or buffer has no repository type and carries
  nothing.
