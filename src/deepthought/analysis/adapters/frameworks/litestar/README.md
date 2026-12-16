# Litestar

Reads the routes a Litestar application declares, from the library's
documented handler API.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Functions decorated with `get`, `post`, `put`, `patch`, `delete`, `head` or `route(path, http_method=...)`, under their Controller's `path` and the `Router(path=..., route_handlers=[...])` and `Litestar(route_handlers=[...])` that list them, across files |

`plugin.py` registers the reader with the service-contracts tool. The
reader prepares over the whole project first (which routers list which
handlers), then reads each file.

## Sources

- [Route handlers](https://docs.litestar.dev/latest/usage/routing/handlers.html)
- [Routing overview](https://docs.litestar.dev/latest/usage/routing/overview.html)

## Known limits

- A path must be a literal string, a list of them, or absent (`/`).
- A project where no source mentions `litestar` is not read.
