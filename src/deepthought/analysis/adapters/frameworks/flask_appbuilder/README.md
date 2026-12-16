# Flask-AppBuilder

Reads the routes of Flask-AppBuilder views and APIs, from the library's
documented classes, through the SCIP index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | Methods decorated with `expose(url, methods)` on repository classes whose bases reach Flask-AppBuilder's view or API classes, under the class's `route_base`; the CRUD routes `ModelRestApi` adds; `include_route_methods` and `exclude_route_methods` when literal |

`plugin.py` registers the route reader with the service-contracts tool.

## Sources

- [Views](https://flask-appbuilder.readthedocs.io/en/latest/views.html)
- [REST API](https://flask-appbuilder.readthedocs.io/en/latest/rest_api.html)

## Known limits

- Only classes the application can register are read: classes no
  repository class extends, and classes passed to a method call such as
  `appbuilder.add_api(ItemApi)`.
- This plugin still imports the Flask plugin's view reader helpers; they
  move into a shared place separately.
