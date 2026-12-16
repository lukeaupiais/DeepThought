# RedBeanNode

RedBeanNode names a table by text, its bean type (`R.find("monitor", ...)`,
`R.dispense("heartbeat")`), so the table a call reads or writes is only in
the string argument. This plugin tells the data-contracts tool which calls
take that name and what they do with the table; the tool follows the text
through the project's own helpers and links the caller to the table.

| Module | Feeds | What it reads |
| --- | --- | --- |
| `data_contracts.py` | data-contracts | Bean types given as text at `load`, `find*`, `findOne`, `count` (reads) and `dispense` (writes), each call identified by the SCIP index |

`plugin.py` registers the reader with the tool.

## Sources

- [RedBeanNode](https://github.com/louislam/redbean-node) (`lib/redbean-node.ts`)

## Known limits

- `store` and `trash` take a bean, not a name: the table they write is the
  one the bean was dispensed or found from, which is not followed.
- Raw SQL (`exec`, `getAll`, `getRow`) is read by the tool's SQL text rule.
- `knex(table)` hands back a query builder; it is not read here.
