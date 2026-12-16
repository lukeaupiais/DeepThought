# SvelteKit

Reads the endpoints of SvelteKit projects, from the file system.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `src/routes/**/+server.{js,ts}` files in projects whose package.json depends on `@sveltejs/kit`: the directories are the route, the methods are the HTTP verbs the module exports, `fallback` takes every other method; under a literal `paths.base` |

`plugin.py` registers the reader with the service-contracts tool. The
reader first finds the SvelteKit projects, then reads each `+server` file.

## Sources

- [Routing: +server](https://svelte.dev/docs/kit/routing#server)
- [Advanced routing](https://svelte.dev/docs/kit/advanced-routing)

## Known limits

- `paths.base` must be a literal in `svelte.config.{js,mjs,cjs,ts}`.
- An optional `[[name]]` segment gives two routes, with and without it.
- This plugin still imports the Next.js plugin's export reader; it moves
  into a shared place separately.
