# Starlette

Reads the routes a Starlette application declares, from the library's
documented routing table.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `Route(path, endpoint, methods=[...])` calls from `starlette.routing`, under every `Mount(path, routes=...)` holding them through `Router`, `Starlette` apps, `Host`, lists and the names they are bound to, across files |

`plugin.py` registers the reader with the service-contracts tool. The
reader prepares over the whole project first (which mounts hold which
routes), then reads each file that declares routes.

## Sources

- [Routing](https://www.starlette.io/routing/)

## Known limits

- Without `methods`, a function endpoint serves GET, and an `HTTPEndpoint`
  class serves the methods it defines.
- A project where no source mentions `starlette` is not read.
