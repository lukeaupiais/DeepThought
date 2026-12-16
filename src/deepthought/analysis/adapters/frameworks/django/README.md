# Django

Reads what a Django project declares, using Django's own rules.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `service_contracts.py` | service-contracts | URLconf routes: `path`, `re_path`, `url` and `include` calls the SCIP index resolves to Django, with their views and HTTP methods |
| `data_contracts.py` | data-contracts | Model column names, asked of Django's own field classes (`native/names.py`) |

`plugin.py` registers the route reader with the service-contracts tool.
The data-contracts tool still imports `data_contracts.py` directly; it moves
behind a registry in a later change.

## Sources

- [URL dispatcher](https://docs.djangoproject.com/en/stable/topics/http/urls/)
- [Field.db_column](https://docs.djangoproject.com/en/stable/ref/models/fields/#db-column)

## Known limits

- A `re_path` regex with alternation, or a character class outside a group,
  is not read; it is reported as unread.
- Column names need the project's declared Django release to install from
  its wheel. A project that declares none gets no names, with a warning.
- Routes a Django REST framework router registers are read with the
  `django_rest_framework` plugin's router reader, which this plugin still
  imports.
