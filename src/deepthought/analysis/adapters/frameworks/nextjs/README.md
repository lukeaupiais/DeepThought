# Next.js

Reads the API routes of Next.js projects, from the file system.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Pages router files under `pages/api/**`, and app router `route.{js,ts}` files with the HTTP verbs they export, in projects whose package.json depends on `next`, under a literal `basePath` |

`plugin.py` registers the reader with the service-contracts tool. The
reader first finds the Next.js projects in the repository, then reads each
route file.

## Sources

- [API routes (pages router)](https://nextjs.org/docs/pages/building-your-application/routing/api-routes)
- [Route handlers (app router)](https://nextjs.org/docs/app/building-your-application/routing/route-handlers)

## Known limits

- A `basePath` must be a literal in `next.config.{js,mjs,cjs,ts}`.
- Route groups, parallel slots, private folders and intercepting routes
  add no route of their own.
- The SvelteKit plugin still imports helpers from this module; they move
  into a shared place separately.
