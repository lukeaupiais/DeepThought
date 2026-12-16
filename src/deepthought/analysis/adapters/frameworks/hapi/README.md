# hapi

Reads the routes of hapi projects.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `x.route(config)` calls with an object literal holding `path` (or a list of them), its `method` and `handler`, in projects whose package.json depends on `@hapi/hapi` or `hapi`; under the `routes: {prefix}` a plugin is registered with |

`plugin.py` registers the reader with the service-contracts tool. The
reader first finds the hapi projects and the plugin prefixes across files,
then reads each file's route configs.

## Sources

- [server.route()](https://hapi.dev/api/#-serverrouteroute)
- [server.register()](https://hapi.dev/api/#-await-serverregisterplugins-options)

## Known limits

- A route config must be an object literal.
- An inline handler, or one from another module, leaves the route to the
  file rather than a declaration.
