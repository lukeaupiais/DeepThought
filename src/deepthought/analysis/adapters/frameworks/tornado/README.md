# Tornado

Reads the routes a Tornado application declares, through the SCIP index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Rules: `(pattern, handler)` tuples and `url(...)` calls whose handler is a repository class reaching Tornado's `RequestHandler` or `WebSocketHandler`, one route per HTTP method the class (or a base) handles |

`plugin.py` registers the route reader with the service-contracts tool.

## Sources

- [Application configuration](https://www.tornadoweb.org/en/stable/web.html#application-configuration)
- [tornado.routing](https://www.tornadoweb.org/en/stable/routing.html)

## Known limits

- A pattern is read with `service_contracts.http.regex_path`: a regex with
  alternation or a character class outside a group is not one fixed path
  and is reported as unread.
- Tornado has no mounting, so the pattern is the whole path.
- The Falcon plugin still imports this module's class helpers; they move
  into a shared place separately.
