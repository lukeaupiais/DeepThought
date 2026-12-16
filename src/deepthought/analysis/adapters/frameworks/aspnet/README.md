# ASP.NET Core

Reads the routes an ASP.NET Core application declares, from C# syntax.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Attribute-routed controller actions (`[HttpGet]`, `[Route]`, ... joined with the class's `[Route]`, with `[controller]`, `[action]` and `[area]` filled in) and minimal API endpoints (`MapGet`, `MapPost`, ..., `MapMethods`, under `MapGroup` prefixes) |

`plugin.py` registers the route reader with the service-contracts tool.

## Sources

- [Routing to controller actions](https://learn.microsoft.com/aspnet/core/mvc/controllers/routing)
- [Minimal API route handlers](https://learn.microsoft.com/aspnet/core/fundamentals/minimal-apis/route-handlers)

## Known limits

- An action with no template on either level is conventionally routed and
  not read.
- A template must be a literal; a group whose receiver is a
  `RouteGroupBuilder` or `IEndpointRouteBuilder` parameter has an unknown
  prefix.
- Route constraints and defaults (`{id:int}`, `{id?}`, `{*rest}`) are read
  as plain parameters.
