# SuperTest

SuperTest sends HTTP requests to an app or server from a test
(`request(app).get("/users")`). The requests it sends are recorded like
any other client's, so the routes a test exercises are linked to it.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `plugin.py` | service-contracts | `CLIENT_METHODS`: the agent's request methods, and the `supertest` function they are called on |

## Sources

- [SuperTest](https://github.com/ladjs/supertest#readme)

## Known limits

- Calls are known by the symbols the TypeScript index gives them, which
  come from `@types/supertest`. JavaScript tests in a project without
  those types are not read.
