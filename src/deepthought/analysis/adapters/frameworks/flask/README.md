# Flask

Reads the Flask routes registered in code, and the resources of
Flask-RESTful, Flask-RESTX and Flask-RESTPlus, through the SCIP index.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | `add_url_rule(rule, endpoint, view_func, methods=...)` on a Flask app or Blueprint, `api.add_resource(Resource, *urls)` and `@api.route(*urls)` on a class; one route per handler method of a class view, under the app, Blueprint, `Api` and `Namespace` prefixes |

`plugin.py` registers the reader with the service-contracts tool, which
gives it the routers (apps and Blueprints) it has read, to resolve a
receiver to its prefixes.

## Sources

- [Flask.add_url_rule](https://flask.palletsprojects.com/en/stable/api/#flask.Flask.add_url_rule)
- [Class-based views](https://flask.palletsprojects.com/en/stable/views/)
- [Flask-RESTX quick start](https://flask-restx.readthedocs.io/en/latest/quickstart.html)

## Known limits

- Routes declared with a decorator on a function (`@app.route`) are read
  by the service-contracts tool's shared web reader, not here yet.
- A prefix part the code does not fix leaves the route's base unknown.
