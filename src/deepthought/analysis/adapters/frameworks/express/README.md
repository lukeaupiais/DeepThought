# Express

Express route handlers are given the request object as their first
parameter and read the parsed body as `req.body`, and the response object
as their second, sending the reply body through it. The service-contracts
tool types the body read as the route's request and the values sent as its
response.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | The reply object: `res.json(body)`, `res.jsonp(body)`, `res.send(body)`, also after `res.status(code)`; the request body: `req.body` |

`plugin.py` registers it with the tool. The routes themselves are read by
the tool's script route readers.

## Sources

- [Express API: res](https://expressjs.com/en/api.html#res)
- [Express API: req.body](https://expressjs.com/en/api.html#req.body)

## Known limits

- Only inline handlers (a function or arrow written as the route's
  handler argument) are read; a handler declared elsewhere is not.
- `res.send` of a string or buffer has no repository type and carries
  nothing.
- `req.body` is untyped unless the code says what it is (a cast, a
  variable's written type, or a typed `Request<..., Body>`).
