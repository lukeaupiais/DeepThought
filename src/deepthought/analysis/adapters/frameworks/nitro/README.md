# Nitro

Reads the server routes of Nuxt and standalone Nitro projects, from the
file system.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Handler files under the server directory's `api` (under the API base, `/api` by default) and `routes` (from `/`); the file's path is the route, a `.get`, `.post`, ... suffix restricts its method |

`plugin.py` registers the reader with the service-contracts tool. The
reader first finds the Nuxt and Nitro projects from their config files,
then reads each handler file.

## Sources

- [Nitro routing](https://nitro.build/guide/routing)
- [Nuxt server directory](https://nuxt.com/docs/guide/directory-structure/server)

## Known limits

- `serverDir`, `srcDir` and `apiBaseURL` must be literals in the config.
- The handler is the module's default export, so the route belongs to the
  file and has no handler declaration.
