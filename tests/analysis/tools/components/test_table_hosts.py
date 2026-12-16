"""Tables linked to the Compose service that runs their database."""

import unittest

from deepthought.analysis.tools.components.tool import bind_table_hosts
from deepthought.core.tools.contracts import NodeData


def service(manifest, name):
    return NodeData(
        ["Component"],
        {
            "qualified_name": "r::%s::compose_service::%s::component"
            % (manifest, name),
            "repo_url": "r",
            "kind": "compose_service",
            "manifest": manifest,
            "name": name,
        },
    )


def table(name, scope):
    return NodeData(
        ["DbTable", "Contract"],
        {
            "qualified_name": "r::%s::%s" % (scope, name),
            "repo_url": "r",
            "scope": scope,
        },
    )


class TableHostTests(unittest.TestCase):
    def test_the_database_service_hosts_its_tables(self):
        nodes = [
            service("compose.yaml", "db"),
            service("compose.yaml", "api"),
            service("deploy/compose.yaml", "db"),
            service("deploy/compose.override.yaml", "db"),
            table("items", "compose:.#db/app"),
            table("jobs", "compose:deploy#db/jobs"),
            # A database no service of that directory runs, and a table
            # keyed to its package rather than to a database.
            table("audit", "compose:other#db/app"),
            table("notes", "api/pyproject.toml"),
        ]
        edges, counts = bind_table_hosts(nodes, "r")
        self.assertEqual(
            sorted(
                (
                    r.type,
                    r.source_match["qualified_name"].split("::")[1],
                    r.target_match["qualified_name"].rsplit("::", 1)[-1],
                    r.properties["rule_id"],
                )
                for r in edges
            ),
            [
                (
                    "HOSTS_TABLE",
                    "compose.yaml",
                    "items",
                    "components.compose-table-host",
                ),
                (
                    "HOSTS_TABLE",
                    "deploy/compose.override.yaml",
                    "jobs",
                    "components.compose-table-host",
                ),
                (
                    "HOSTS_TABLE",
                    "deploy/compose.yaml",
                    "jobs",
                    "components.compose-table-host",
                ),
            ],
        )
        self.assertEqual(counts, {"tables_hosted": 2, "tables_unhosted": 1})


if __name__ == "__main__":
    unittest.main()
