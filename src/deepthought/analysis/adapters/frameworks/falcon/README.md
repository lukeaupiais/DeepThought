# Falcon

Reads the routes a Falcon application declares, through the SCIP index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `app.add_route(uri_template, resource, suffix=None)` calls on a `falcon.App` (`falcon.asgi.App`, the older `falcon.API`): one route per responder `on_<method>` (or `on_<method>_<suffix>`) of the resource's class or a repository base |

`plugin.py` registers the route reader with the service-contracts tool.

## Sources

- [App.add_route](https://falcon.readthedocs.io/en/stable/api/app.html#falcon.App.add_route)
- [Routing](https://falcon.readthedocs.io/en/stable/api/routing.html)

## Known limits

- The resource must be a constructor call of a repository class, written
  in the call or bound once to a name in the same scope.
- Falcon has no mounting, so the template is the whole path.
- This plugin still imports the Tornado plugin's class helpers; they move
  into a shared place separately.
